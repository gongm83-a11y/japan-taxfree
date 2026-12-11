from dataclasses import dataclass, fields
from pathlib import Path

try:
    import tomllib            # Python 3.11+
except ImportError:           # 3.10 이하
    import tomli as tomllib   # pip install tomli


@dataclass(frozen=True)
class Rules:
    threshold_yen: int = 5000
    inclusive: bool = True
    effective_date: str = ""
    verified_on: str = ""
    source_url: str = ""


def load_rules(path: str = "rules.toml") -> Rules:
    p = Path(path)
    if not p.exists():
        return Rules()
    data = tomllib.loads(p.read_text(encoding="utf-8")).get("rules", {})
    known = {f.name for f in fields(Rules)}
    return Rules(**{k: v for k, v in data.items() if k in known})