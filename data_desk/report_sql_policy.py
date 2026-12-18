"""Constrain the Oracle SQL that Data Desk can submit as a report."""

from sqlglot import exp


# These built-ins perform calculations or read the values already supplied to
# the query. Package routines, object methods and user-defined calls are outside
# the report SQL contract.
_REPORT_FUNCTIONS = frozenset("""
    ABS ACOS ADD_MONTHS APPROX_COUNT_DISTINCT APPROX_MEDIAN APPROX_PERCENTILE
    ASCII ASCIISTR ASIN ATAN ATAN2 AVG BITAND CAST CEIL CHR COALESCE COLLATION
    CONCAT CONVERT CORR CORR_K CORR_S COS COSH COUNT COVAR_POP COVAR_SAMP
    CUME_DIST CURRENT_DATE CURRENT_TIMESTAMP DECODE DENSE_RANK DUMP EXP EXTRACT
    FIRST_VALUE FLOOR FROM_TZ GREATEST GROUPING GROUPING_ID INITCAP INSTR INSTRB
    INSTRC INSTR2 INSTR4 JSON_ARRAY JSON_ARRAYAGG JSON_EXISTS JSON_OBJECT
    JSON_OBJECTAGG JSON_QUERY JSON_SERIALIZE JSON_VALUE LAG LAST_DAY LAST_VALUE
    LEAD LEAST LENGTH LENGTHB LENGTHC LENGTH2 LENGTH4 LISTAGG LN LOCALTIMESTAMP
    LOG LOWER LPAD LTRIM MAX MEDIAN MIN MOD MONTHS_BETWEEN NANVL NCHR NEW_TIME
    NEXT_DAY NLS_INITCAP NLS_LOWER NLS_UPPER NLSSORT NTH_VALUE NTILE NULLIF
    NUMTODSINTERVAL NUMTOYMINTERVAL NVL NVL2 ORA_HASH PERCENT_RANK PERCENTILE_CONT
    PERCENTILE_DISC POWER RANK RATIO_TO_REPORT REGEXP_COUNT REGEXP_INSTR
    REGEXP_LIKE REGEXP_REPLACE REGEXP_SUBSTR REGR_AVGX REGR_AVGY REGR_COUNT
    REGR_INTERCEPT REGR_R2 REGR_SLOPE REGR_SXX REGR_SXY REGR_SYY REMAINDER REPLACE
    REVERSE ROUND ROW_NUMBER RPAD RTRIM SIGN SIN SINH SOUNDEX SQRT STDDEV
    STDDEV_POP STDDEV_SAMP SUBSTR SUBSTRB SUBSTRC SUBSTR2 SUBSTR4 SUM SYS_CONNECT_BY_PATH
    SYS_EXTRACT_UTC SYS_GUID SYSTIMESTAMP TAN TANH TO_BINARY_DOUBLE TO_BINARY_FLOAT TO_CHAR
    TO_CLOB TO_DATE TO_DSINTERVAL TO_MULTI_BYTE TO_NCHAR TO_NCLOB TO_NUMBER
    TO_SINGLE_BYTE TO_TIMESTAMP TO_TIMESTAMP_TZ TO_YMINTERVAL TRANSLATE TRIM
    TRUNC TZ_OFFSET UNISTR UPPER VALIDATE_CONVERSION VAR_POP VAR_SAMP VARIANCE
    VSIZE WIDTH_BUCKET
""".split())

# These grammar elements can precede a parenthesis without calling code. The
# parsed expression is also checked so a callable spelling can't use this list.
_PAREN_SYNTAX = frozenset("""
    ALL AND ANY AS BETWEEN BY CASE CROSS CUBE DISTINCT ELSE EXCEPT EXISTS FETCH FROM GROUP
    GROUPS HAVING IN INNER INTERSECT JOIN KEEP LATERAL LEFT LIKE MINUS MODEL NOCYCLE NOT OFFSET ON OR
    OUTER OVER PARTITION PIVOT PRIOR RANGE RIGHT ROLLUP ROWS SAMPLE SELECT SETS SOME
    SUBPARTITION THEN UNION UNPIVOT USING WHEN WHERE WITH
    BINARY_DOUBLE BINARY_FLOAT CHAR CHARACTER DEC DECIMAL FLOAT INTERVAL NCHAR
    NUMBER NUMERIC NVARCHAR2 RAW TIMESTAMP VARCHAR VARCHAR2
""".split())
_CALL_OR_SYNTAX = _REPORT_FUNCTIONS | _PAREN_SYNTAX


def check_report_source(statement, tokens):
    aliases = {
        alias.this.meta.get("start")
        for alias in statement.find_all(exp.TableAlias)
        if alias.columns and isinstance(alias.this, exp.Identifier)
    }
    token_at = {token.start(): token for token in tokens}
    for index, token in enumerate(tokens):
        text = token.group()
        if text == "@":
            raise ValueError("Report queries cannot use database links.")
        if (text.upper() == "EXTERNAL" and index + 1 < len(tokens)
                and tokens[index + 1].group().upper() in {"(", "MODIFY"}):
            raise ValueError("Report queries cannot define or modify external tables.")
        if index and tokens[index - 1].group() == "." and text.strip('"').upper() == "NEXTVAL":
            raise ValueError("Report queries cannot advance Oracle sequences.")
        if text != "(" or not index:
            continue
        name = tokens[index - 1]
        name_text = name.group()
        quoted = name.lastgroup == "quoted" and name_text.startswith('"')
        if name.lastgroup != "word" and not quoted:
            continue
        if name.start() in aliases:
            continue
        if index + 2 < len(tokens) and tokens[index + 1].group() == "+" and tokens[index + 2].group() == ")":
            continue  # Oracle's outer-join marker on a column reference.
        qualified = index > 1 and tokens[index - 2].group() == "."
        if qualified or quoted or name_text.upper() not in _CALL_OR_SYNTAX:
            raise ValueError("Report queries may call only supported built-in Oracle functions.")

    for call in statement.find_all(exp.Func):
        origin = token_at.get(call.meta.get("start"))
        if isinstance(call.parent, exp.Dot) or (origin and origin.group().upper() not in _REPORT_FUNCTIONS) or (
            isinstance(call, exp.Anonymous) and call.name.upper() not in _REPORT_FUNCTIONS
        ):
            raise ValueError("Report queries may call only supported built-in Oracle functions.")
