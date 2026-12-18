from pathlib import Path

from .models import Kind


SOURCE_EXTENSIONS = frozenset({
    ".c", ".cc", ".cpp", ".cs", ".css", ".go", ".h", ".hpp", ".htm", ".html",
    ".java", ".js", ".jsx", ".kt", ".mjs", ".php", ".py", ".rb", ".rs", ".scss",
    ".swift", ".toml", ".ts", ".tsx", ".xml", ".yaml", ".yml",
})
SQL_EXTENSIONS = frozenset({".sql", ".pls", ".plsql", ".pks", ".pkb", ".prc", ".fnc"})
TEXT_EXTENSIONS = SOURCE_EXTENSIONS | SQL_EXTENSIONS | {".txt", ".csv", ".tsv", ".md", ".log", ".json"}


def extension(name):
    return Path(name).suffix.lower()


def is_editable_text(entry):
    return entry.kind in (Kind.SQL, Kind.DIAGRAM) or (
        entry.kind == Kind.FILE and extension(entry.name) in TEXT_EXTENSIONS
    )
