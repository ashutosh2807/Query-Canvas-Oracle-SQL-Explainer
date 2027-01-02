"""Oracle sessions used by the ETL worker and its metadata jobs."""

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date as dt_date, datetime, time as dt_time
from decimal import Decimal
from hashlib import sha256
from importlib import import_module
from threading import Lock


MAX_BLOB_BYTES = 32 * 1024 * 1024
_PROFILE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
_ENV_NAME = re.compile(r"[A-Z_][A-Z_0-9]*")
_CLIENT_INIT_LOCK = Lock()
_IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9_$#]{0,127}")
_ERROR_CODE = re.compile(r"(?:ORA|DPI|DPY)-[0-9]{4,5}")
_UNKNOWN_SESSION_ERRORS = {
    "ORA-00028", "ORA-01012", "ORA-03113", "ORA-03114", "ORA-03135",
    "DPI-1010", "DPI-1067", "DPI-1080", "DPY-4011", "DPY-4024",
}
_ORACLE_HINTS = {
    "ORA-00001": "a uniqueness constraint was violated",
    "ORA-00904": "a column or identifier was invalid",
    "ORA-00942": "a table or view was unavailable to the Oracle account",
    "ORA-01008": "one or more Oracle bind variables were missing",
    "ORA-01017": "Oracle authentication failed",
    "ORA-01031": "the Oracle account lacked a required privilege",
    "ORA-01400": "a required column received a null value",
    "ORA-01722": "a value could not be converted to an Oracle number",
    "ORA-02291": "a referenced row was missing",
    "ORA-06550": "Oracle rejected the PL/SQL call or its argument types",
    "DPY-4011": "the Oracle connection was lost",
    "DPY-4024": "the Oracle call timed out",
}


class OracleConfigurationError(ValueError):
    """A requested profile, routine, identifier, or type is not configured."""


class OracleOperationError(RuntimeError):
    def __init__(self, message, *, code=None, uncertain=False):
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain


@dataclass(frozen=True)
class OracleProfile:
    dsn: str
    user: str
    password_env: str
    routines: frozenset
    test_profile: str | None
    test_only: bool
    call_timeout_ms: int
    max_blob_bytes: int
    encrypted_password: str = field(default="", repr=False)


def _routine_name(name):
    parts = name.split(".") if isinstance(name, str) else []
    if len(parts) not in (2, 3) or not all(_IDENTIFIER.fullmatch(part) for part in parts):
        raise OracleConfigurationError("Enter a schema-qualified Oracle routine name.")
    return name.upper()


def _profile_integer(config, field, default, maximum):
    value = config.get(field, default)
    if type(value) is not int or not 0 < value <= maximum:
        raise OracleConfigurationError(f"Oracle {field} must be between 1 and {maximum}.")
    return value


def _load_environment_profiles():
    try:
        raw_profiles = json.loads(os.environ.get("ETL_ORACLE_PROFILES") or "{}")
    except (ValueError, RecursionError):
        raise OracleConfigurationError("ETL_ORACLE_PROFILES must contain a JSON object.") from None
    if not isinstance(raw_profiles, dict):
        raise OracleConfigurationError("ETL_ORACLE_PROFILES must contain a JSON object.")

    profiles = {}
    for name, config in raw_profiles.items():
        if not _PROFILE_NAME.fullmatch(name) or not isinstance(config, dict):
            raise OracleConfigurationError("An Oracle connection profile is invalid.")
        dsn = config.get("dsn")
        user = config.get("user")
        password_env = config.get("password_env")
        if not isinstance(dsn, str) or not dsn.strip() or not isinstance(user, str) or not user.strip():
            raise OracleConfigurationError(f"Oracle profile {name} requires a database DSN and user.")
        if not isinstance(password_env, str) or not _ENV_NAME.fullmatch(password_env):
            raise OracleConfigurationError(f"Oracle profile {name} requires a password environment variable name.")
        routines = config.get("routines", [])
        test_profile = config.get("test_profile")
        test_only = config.get("test_only", False)
        if not isinstance(routines, list) or type(test_only) is not bool:
            raise OracleConfigurationError(f"Check the routines and test_only settings for Oracle profile {name}.")
        if test_profile is not None and (
            not isinstance(test_profile, str) or not _PROFILE_NAME.fullmatch(test_profile) or test_only
        ):
            raise OracleConfigurationError(f"Oracle profile {name} has an invalid test_profile setting.")
        profiles[name] = OracleProfile(
            dsn.strip(), user.strip(), password_env, frozenset(_routine_name(item) for item in routines),
            test_profile, test_only, _profile_integer(config, "call_timeout_ms", 900_000, 86_400_000),
            _profile_integer(config, "max_blob_bytes", MAX_BLOB_BYTES, MAX_BLOB_BYTES),
        )

    return profiles


def _managed_profiles():
    from .connection_models import OracleConnection

    return {row.name: _managed_profile(row) for row in OracleConnection.objects.all()}


def _managed_profile(row):
    return OracleProfile(
        row.dsn, row.username, "", frozenset(row.routines), row.test_profile or None,
        row.test_only, 900_000, MAX_BLOB_BYTES, row.password_encrypted,
    )


def _validate_profiles(profiles):
    production_identities = {
        (profile.dsn.casefold(), profile.user.casefold())
        for profile in profiles.values() if not profile.test_only
    }
    for name, profile in profiles.items():
        if profile.test_only and (profile.dsn.casefold(), profile.user.casefold()) in production_identities:
            raise OracleConfigurationError(f"Oracle test profile {name} must use a separate database or account.")
        if profile.test_profile:
            test = profiles.get(profile.test_profile)
            if test is None or not test.test_only:
                raise OracleConfigurationError(f"Configure a test-only Oracle profile for {name}.")
    return profiles


def _load_profiles():
    managed = _managed_profiles()
    environment = _load_environment_profiles()
    env_names = {name.casefold() for name in environment}
    if any(name.casefold() in env_names for name in managed):
        raise OracleConfigurationError("An Oracle profile name is present in both Settings and the server environment.")
    return _validate_profiles({**managed, **environment})


def oracle_profiles(*, include_status=False):
    """Return profiles the UI can name, with no connection details."""
    profiles = _load_profiles()
    states = {}
    if include_status:
        from .connection_service import connection_states

        states = connection_states(profiles)
    return {
        name: {"test_available": bool(profile.test_profile), **states.get(name, {})}
        for name, profile in profiles.items() if not profile.test_only
    }


def _production_profile(profiles, profile_name):
    profile = profiles.get(profile_name) if isinstance(profile_name, str) else None
    if profile is None or profile.test_only:
        raise OracleConfigurationError("Choose a configured Oracle connection profile.")
    return profile


def _target_fingerprint(profile):
    target = json.dumps((profile.dsn, profile.user), separators=(",", ":"))
    return sha256(target.encode("ascii")).hexdigest()


def oracle_target_fingerprint(profile_name):
    """Identify a configured database and account independently of its password."""
    return _target_fingerprint(_production_profile(_load_profiles(), profile_name))


def _translate_error(error, operation, *, uncertain=False):
    detail = error.args[0] if error.args else None
    code = getattr(detail, "full_code", None)
    if not isinstance(code, str) or not _ERROR_CODE.fullmatch(code):
        code = None
    message = f"Oracle {operation} failed"
    if code:
        message += f" ({code})"
        if code in _ORACLE_HINTS:
            message += f" because {_ORACLE_HINTS[code]}"
    return OracleOperationError(
        f"{message}.", code=code, uncertain=uncertain or code in _UNKNOWN_SESSION_ERRORS,
    )


@contextmanager
def open_oracle(profile_name, *, test=False, expected_target=None):
    """Open one Oracle session. Flow commits are suppressed on test-only sessions."""
    profiles = _load_profiles()
    profile = _production_profile(profiles, profile_name)
    if test:
        if profile.test_profile is None:
            raise OracleConfigurationError("This connection has no isolated Oracle test profile.")
        profile = profiles[profile.test_profile]
    if expected_target is not None and expected_target != _target_fingerprint(profile):
        raise OracleConfigurationError("The Oracle connection target could not be verified. Prepare a new transfer.")
    with _open_profile(profile, test=test) as session:
        yield session


def probe_oracle(profile):
    """Use the worker's real Oracle session and verify a read-only SQL round trip."""
    with _open_profile(profile, probe=True) as session:
        if session.execute_sql("SELECT 1 FROM DUAL", {}, fetch_scalar=True) != 1:
            raise OracleOperationError("Oracle returned an unexpected connection check result.")


@contextmanager
def _open_profile(profile, *, test=False, probe=False):
    if profile.encrypted_password:
        from .connection_service import decrypt_password

        password = decrypt_password(profile.encrypted_password)
    else:
        password = os.environ.get(profile.password_env)
    if not password:
        raise OracleConfigurationError(f"Set the Oracle password in {profile.password_env} on the worker.")
    try:
        driver = import_module("oracledb")
    except ImportError:
        raise OracleConfigurationError("Install requirements-etl.txt in the worker environment.") from None
    client_dir = os.environ.get("ETL_ORACLE_CLIENT_LIB_DIR")
    if client_dir:
        try:
            with _CLIENT_INIT_LOCK:
                driver.init_oracle_client(lib_dir=client_dir)
        except driver.Error as error:
            raise _translate_error(error, "client initialization") from None
    try:
        connection = driver.connect(
            user=profile.user, password=password, dsn=profile.dsn,
            tcp_connect_timeout=5 if probe else 10, retry_count=0,
        )
    except driver.Error as error:
        raise _translate_error(error, "connection") from None

    adapter = OracleSession(connection, driver, profile, test=test)
    try:
        with adapter.operation("session configuration"):
            connection.autocommit = False
            connection.call_timeout = min(profile.call_timeout_ms, 5000) if probe else profile.call_timeout_ms
        yield adapter
    except BaseException:
        try:
            connection.close()
        except driver.Error:
            pass
        raise
    else:
        try:
            if test:
                adapter.rollback()
        finally:
            with adapter.operation("session close"):
                connection.close()


class OracleSession:
    def __init__(self, connection, driver, profile, *, test):
        self.connection = connection
        self.driver = driver
        self.profile = profile
        self.test = test

    @contextmanager
    def operation(self, name, *, uncertain=False):
        try:
            yield
        except self.driver.Error as error:
            raise _translate_error(error, name, uncertain=uncertain and not self.test) from None

    def commit(self):
        if not self.test:
            with self.operation("commit", uncertain=True):
                self.connection.commit()

    def rollback(self):
        with self.operation("rollback"):
            self.connection.rollback()

    def cancel(self):
        with self.operation("cancellation"):
            self.connection.cancel()

    def _driver_type(self, kind):
        driver_types = {
            "number": Decimal,
            "date": self.driver.DB_TYPE_DATE,
            "timestamp": self.driver.DB_TYPE_TIMESTAMP,
            "text": self.driver.DB_TYPE_VARCHAR,
            "boolean": self.driver.DB_TYPE_BOOLEAN,
            "blob": self.driver.DB_TYPE_BLOB,
        }
        if kind not in driver_types:
            raise OracleConfigurationError("Choose a supported Oracle bind or return type.")
        return driver_types[kind]

    def _bind(self, cursor, value, kind):
        if kind and (value is None or kind in {"blob", "timestamp"}):
            variable = cursor.var(self._driver_type(kind))
            if value is not None:
                variable.setvalue(0, value)
            return variable
        return value

    def _bind_args(self, cursor, args, arg_types):
        if arg_types is None:
            return list(args)
        if len(arg_types) != len(args):
            raise OracleConfigurationError("Oracle arguments require one type per argument.")
        return [self._bind(cursor, value, kind) for value, kind in zip(args, arg_types)]

    def _result(self, value):
        limit = self.profile.max_blob_bytes
        if hasattr(value, "size") and hasattr(value, "read"):
            if value.size() > limit:
                raise OracleOperationError(f"Oracle LOB exceeds the {limit:,}-byte output limit.")
            value = value.read(offset=1, amount=limit + 1)
        if isinstance(value, (bytearray, memoryview)):
            value = bytes(value)
        if isinstance(value, bytes) and len(value) > limit:
            raise OracleOperationError(f"Oracle BLOB exceeds the {limit:,}-byte output limit.")
        return value

    def execute_sql(self, sql, bindings, *, fetch_scalar=False, bind_types=None):
        with self.operation("statement"), self.connection.cursor() as cursor:
            if fetch_scalar:
                cursor.arraysize = 1
                cursor.prefetchrows = 1
            if bind_types:
                bindings = {
                    name: self._bind(cursor, value, bind_types.get(name)) for name, value in bindings.items()
                }
            cursor.execute(sql, bindings, fetch_decimals=True, fetch_lobs=True)
            if not fetch_scalar:
                return cursor.rowcount
            row = cursor.fetchone()
            return self._result(row[0]) if row else None

    def _allowed_routine(self, name):
        name = _routine_name(name)
        if name not in self.profile.routines:
            raise OracleConfigurationError(f"Oracle routine {name} is not approved for this connection.")
        return name

    def call_function(self, name, args, return_type, *, arg_types=None):
        name = self._allowed_routine(name)
        with self.operation("function", uncertain=True), self.connection.cursor() as cursor:
            values = self._bind_args(cursor, args, arg_types)
            return self._result(cursor.callfunc(name, self._driver_type(return_type), values))

    def call_procedure(self, name, args, out_type, *, arg_types=None):
        name = self._allowed_routine(name)
        with self.operation("procedure", uncertain=True), self.connection.cursor() as cursor:
            values = self._bind_args(cursor, args, arg_types)
            output = cursor.var(self._driver_type(out_type)) if out_type else None
            cursor.callproc(name, values + [output] if output is not None else values)
            return self._result(output.getvalue()) if output is not None else None

    def holiday_dates(self, table, date_column, description_column, start, end):
        """Read a holiday table inside a date window. Returns ``{date: description}``.

        The statement is read-only. Date values that Oracle returns as TIMESTAMP
        or VARCHAR in ISO form are accepted so a DATE column is not required.
        """
        owner, name = _split_table(table)
        date_expr = _quote_identifier(_identifier(date_column))
        target = _quote_identifier(name)
        if owner:
            target = f"{_quote_identifier(owner)}.{target}"
        columns = [date_expr]
        if description_column:
            columns.append(_quote_identifier(_identifier(description_column)))
        sql = f"SELECT {', '.join(columns)} FROM {target} WHERE {date_expr} >= :from_date AND {date_expr} <= :to_date"
        binds = {"from_date": datetime.combine(start, dt_time()), "to_date": datetime.combine(end, dt_time(23, 59, 59))}
        result = {}
        with self.operation("holiday lookup"), self.connection.cursor() as cursor:
            cursor.execute(sql, binds)
            for row in cursor.fetchall():
                day = _holiday_date(row[0])
                if day is not None:
                    result[day] = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
        return result

    def table_columns(self, owner, table):
        binds = {"owner": _identifier(owner) if owner else None, "table_name": _identifier(table)}
        with self.operation("column lookup"), self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT column_name, data_type, nullable, column_id FROM all_tab_columns "
                "WHERE owner = COALESCE(:owner, SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')) "
                "AND table_name = :table_name AND column_id IS NOT NULL ORDER BY column_id",
                binds,
            )
            return [
                {"name": name, "identifier": _metadata_identifier(name), "data_type": data_type,
                 "nullable": nullable == "Y", "position": position}
                for name, data_type, nullable, position in cursor.fetchall()
            ]


def _quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def _split_table(table):
    """Split ``OWNER.TABLE`` into validated identifiers; the owner may be absent."""
    parts = str(table).strip().split(".")
    if len(parts) == 1:
        return None, _identifier(parts[0])
    if len(parts) == 2:
        return _identifier(parts[0]), _identifier(parts[1])
    raise OracleConfigurationError("Enter a holiday table such as REPORTING.HOLIDAY_MASTER.")


def _holiday_date(value):
    """Accept DATE, TIMESTAMP and ISO text from a holiday date column."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, dt_date):
        return value
    if isinstance(value, str):
        for form in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                return datetime.strptime(value.strip(), form).date()
            except ValueError:
                continue
    return None


def _metadata_identifier(name):
    return name if _IDENTIFIER.fullmatch(name) and name == name.upper() else _quote_identifier(name)


def _identifier(value):
    if not isinstance(value, str):
        raise OracleConfigurationError("Enter an Oracle schema, table, or column identifier.")
    value = value.strip()
    if _IDENTIFIER.fullmatch(value):
        return value.upper()
    if re.fullmatch(r'"(?:[^"\x00-\x1f]|""){1,128}"', value):
        return value[1:-1].replace('""', '"')
    raise OracleConfigurationError("Enter a valid Oracle schema, table, or column identifier.")


def build_insert_select(owner, table, source_sql, mappings):
    """Generate an INSERT SELECT with ordered target and source result columns."""
    from .definition import prepare_sql

    if not isinstance(mappings, dict) or not 1 <= len(mappings) <= 1000:
        raise OracleConfigurationError("Map at least one source column to a target column.")
    target_table = _quote_identifier(_identifier(table))
    if owner:
        target_table = f"{_quote_identifier(_identifier(owner))}.{target_table}"
    destination = {}
    for target, source in mappings.items():
        target = _identifier(target)
        if target in destination:
            raise OracleConfigurationError("Map each target column only once.")
        destination[target] = _identifier(source)

    select, _ = prepare_sql(source_sql, "select")
    target_columns = ", ".join(_quote_identifier(name) for name in destination)
    source_columns = ", ".join(f"src.{_quote_identifier(name)}" for name in destination.values())
    return f"INSERT INTO {target_table} ({target_columns})\nSELECT {source_columns}\nFROM (\n{select}\n) src"
