"""Discover containers and switch only the workbench's disposable Oracle session."""

from etl.oracle import OracleOperationError


# Avoid needing grants on V$PDBS or CDB_* views. Query container names in one
# server round trip, including PDBs that exist but cannot currently be opened.
_NAMES = """
    SELECT CON_ID_TO_CON_NAME(level) FROM SYS.DUAL
    WHERE CON_ID_TO_CON_NAME(level) IS NOT NULL
    CONNECT BY level <= 4098
"""


def valid_container(value):
    return (isinstance(value, str) and value.isprintable() and value.strip() == value and
            0 < len(value.encode()) <= 128 and not value.upper().endswith("$SEED") and
            '"' not in value and "." not in value)


def _current(session):
    with session.operation("current container lookup"), session.connection.cursor() as cursor:
        cursor.execute("SELECT SYS_CONTEXT('USERENV', 'CON_NAME') FROM SYS.DUAL")
        name = cursor.fetchone()[0]
    if not valid_container(name):
        raise OracleOperationError("Oracle did not return a usable container name. Use the connection default.")
    return name


def list_containers(session):
    current = _current(session)
    with session.operation("container discovery"), session.connection.cursor() as cursor:
        cursor.execute(_NAMES)
        others = {row[0] for row in cursor if valid_container(row[0])}
    return {"current": current, "containers": [current, *sorted(others - {current})]}


def select_container(session, name, discovery=None):
    """Only use a name returned by Oracle. Never open a PDB or change the saved profile."""
    discovery = discovery or list_containers(session)
    if not valid_container(name) or name not in discovery["containers"]:
        raise OracleOperationError("Container is no longer visible to this connection. Reload the container list.")
    current = _current(session)
    if current == name:
        return
    try:
        with session.operation("container switch"), session.connection.cursor() as cursor:
            cursor.execute(f'ALTER SESSION SET CONTAINER = "{name}"')
    except OracleOperationError as exc:
        if exc.code == "ORA-65024":
            raise OracleOperationError("Closed (ORA-65024). Retry when the PDB is open.", code=exc.code) from exc
        if exc.code in {"ORA-01031", "ORA-01045", "ORA-65048", "ORA-65040"}:
            raise OracleOperationError(f"Cannot switch to this container with the saved profile ({exc.code}).",
                                       code=exc.code) from exc
        raise
    if _current(session) != name:
        raise OracleOperationError("Oracle did not confirm the selected container. No objects were read.")
