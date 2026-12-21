"""B01-02 迁移核心：冻结基线 + 显式连接的 schema 准入；B03-01 增版本链 head。

本模块只做两件事：

1. 在一个**调用者显式传入**的 SQLAlchemy ``Connection`` 上检查数据库结构；
2. 依据检查结果决定 created / adopted / unchanged / upgraded，或在不改动任何
   内容的前提下拒绝。

两个入口：

* ``ensure_baseline`` 继续**只**识别/建成冻结基线 ``0001_baseline``，绝不偷偷
  升级到新 head（B01 已验收行为不变）；
* ``ensure_current``（B03-01，B05-01/B08-B1/B09-2 扩展至 0005）把库带到显式
  ``HEAD_REVISION``：空库→0001→0002→0003→0004→0005 created；无版本精确 0001 库先严格
  识别/adopt→upgrade；已知 0001/0002/0003/0004 且结构精确→upgraded；当前 head 且 schema
  精确→unchanged。无版本当前 schema **不**自动 stamp；未知/畸形 revision、任一已知
  version 下的漂移/多余对象无损拒绝。

它不读取 ``.env``、不调用 ``get_settings``、不连接或引用 ``app.core.db.engine``、
不启动应用。非 SQLite 方言一律拒绝：目前只对真实使用的 SQLite 文件声明支持，
不宣称 MySQL 迁移已可用。

期望结构：冻结 0001 期望来自其静态 DDL（Alembic「离线 as_sql」生成文本再解析，
不连接、不执行、与当前 ``Base.metadata`` 无关）。当前 head 期望由**显式私有参考
连接**在进程私有内存库上运行已批准 revision 链（0001→0002→0003→0004→0005）后反射得到——不扩展
旧受限 DDL parser 去解析复杂 batch SQL，不运行任意未批准 revision，不读业务正文。

比较内容：表集合、列名/类型/长度/nullable/PK/server default、外键目标与 ON DELETE、
唯一约束、索引（列+唯一性+部分/表达式语义）。不比较 Python 端 default、列顺序、
索引名、行数据。SQLite 对默认值的等价写法（``42``/``'42'``、``CURRENT_TIMESTAMP``/
``datetime('now')``）按 SQLite 自己的语义归一，其余只做字面量级别的等价判断，
不实现通用表达式解析。

事务所有权：两个入口都只用调用者传入的 Connection，**自己**开启并提交写入事务；
调用者已有未提交事务时在检查前拒绝（``ActiveTransactionError``），绝不 ``commit``
调用者的写入。只读路径不提交任何东西（SQLAlchemy 反射触发的隐式事务由本模块结束）。
"""
from __future__ import annotations

import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.ddl.impl import DefaultImpl
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

BASELINE_REVISION = "0001_baseline"
MID_REVISION = "0002_transaction_foundation"
REV_0003 = "0003_task_planned_start_time"
REV_0004 = "0004_academic_import"
REV_0005 = "0005_academic_calendar_schedule"
REV_0006 = "0006_academic_source_provenance"
REV_0007 = "0007_academic_graduation_rules"
REV_0008 = "0008_track_targets"
REV_0009 = "0009_m1_foundation"
REV_0010 = "0010_m2a_rag_ingestion"
REV_0011 = "0011_m2b_hybrid_rag"
REV_0012 = "0012_m3b_notifications"
REV_0013 = "0013_m3d_personal_wiki"
REV_0014 = "0014_m4b_community"
REV_0015 = "0015_remove_community"
HEAD_REVISION = REV_0015
# 已批准 revision 链（顺序：旧→新）。只运行链上的 revision，不运行任意脚本。
_KNOWN_REVISIONS = (BASELINE_REVISION, MID_REVISION, REV_0003, REV_0004, REV_0005, REV_0006, REV_0007, REV_0008, REV_0009, REV_0010, REV_0011, REV_0012, REV_0013, REV_0014, HEAD_REVISION)
_SUPPORTED_DIALECT = "sqlite"
_LAYOUT_DIR = Path(__file__).resolve().parents[2] / "migrations"
_VERSION_TABLE = "alembic_version"
_INTERNAL_PREFIX = "sqlite_"
_OFFLINE_URL = "sqlite://"


class MigrationError(Exception):
    """迁移核心的基类错误：调用方不应把未通过检查的库当成可用库。"""


class SchemaMismatchError(MigrationError):
    """现有结构与冻结基线不一致。差异只描述结构，不含行数据。"""

    def __init__(self, differences: Iterable[str], message: str = "数据库结构与冻结基线不一致"):
        self.differences = tuple(differences)
        self.message = message
        super().__init__(f"{message}：{'; '.join(self.differences) or '未知差异'}")


class UnsupportedRevisionError(MigrationError):
    """``alembic_version`` 存在但不是已知基线（未知值、多行、畸形表）。"""


class UnsupportedDialectError(MigrationError):
    """当前方言尚未验证（只支持 SQLite 文件库）。"""


class ActiveTransactionError(MigrationError):
    """调用者的 Connection 上有未提交事务：迁移核心不接手、不提交它。"""


@dataclass(frozen=True)
class MigrationResult:
    action: str  # created / adopted / unchanged / upgraded（upgraded：有版本旧 head 升级）
    revision: str
    tables: int
    differences: tuple[str, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# 结构描述
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Column:
    name: str
    type: str
    nullable: bool
    primary_key: bool
    server_default: _ServerDefault | None = None


@dataclass(frozen=True)
class _ForeignKey:
    columns: tuple[str, ...]
    referred_table: str
    referred_columns: tuple[str, ...]
    ondelete: str | None


@dataclass(frozen=True)
class _Unique:
    columns: tuple[str, ...]


@dataclass(frozen=True)
class _Index:
    # 冻结基线只有普通列索引；任何部分/表达式语义都记在这里而不是丢弃。
    columns: tuple[str, ...]
    unique: bool
    where: str | None = None
    expressions: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Table:
    name: str
    columns: dict[str, _Column]
    foreign_keys: tuple[_ForeignKey, ...]
    uniques: tuple[_Unique, ...]
    indexes: tuple[_Index, ...]


@dataclass(frozen=True)
class _Schema:
    tables: dict[str, _Table]


# ---------------------------------------------------------------------------
# 类型归一化：声明类型 → SQLite 语义
# ---------------------------------------------------------------------------
_INT_TYPES = {"INTEGER", "INT", "BIGINT", "SMALLINT", "TINYINT", "MEDIUMINT"}
_STRING_TYPES = {"VARCHAR", "NVARCHAR", "CHAR", "NCHAR", "STRING", "CLOB", "TEXT"}
_NUMERIC_TYPES = {"NUMERIC", "DECIMAL", "NUMBER"}
_TYPE_RE = re.compile(r"^\s*([A-Z0-9_ ]+?)\s*(?:\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?\s*$")


def _normalize_type(raw: str) -> str:
    """把 SQLite 声明类型折叠成可比对的规范名。

    SQLite 按亲和性处理类型，但字符串长度与数值精度仍是结构的一部分，
    因此保留长度/精度；等价写法（``VARCHAR (64)``、``BOOL``/``BOOLEAN``、
    ``INTEGER``/``BIGINT``）归一，避免无意义误拒。
    """
    text = (raw or "").strip().upper()
    if text in {"TIMESTAMP WITHOUT TIME ZONE", "TIMESTAMP WITH TIME ZONE"}:
        return "DATETIME"
    match = _TYPE_RE.match(text)
    if not match:
        return text
    base = match.group(1).strip()
    length = match.group(2)
    scale = match.group(3)

    if base in {"BOOL", "BOOLEAN"}:
        return "BOOLEAN"
    if base in {"DATETIME", "TIMESTAMP"}:
        return "DATETIME"
    if base == "DATE":
        return "DATE"
    if base in {"FLOAT", "REAL", "DOUBLE", "DOUBLE PRECISION"}:
        return "FLOAT"
    if base in {"TEXT", "CLOB"}:
        return "TEXT"
    if base == "BLOB":
        return "BLOB"
    if base in _STRING_TYPES:
        return f"STRING({length})" if length else "TEXT"
    if base in _INT_TYPES:
        return "INTEGER"
    if base in _NUMERIC_TYPES:
        return f"NUMERIC({length},{scale or '0'})" if length else "NUMERIC"
    return f"{base}({length})" if length else base


def _normalize_ondelete(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip().upper().replace("_", " ")


# ---------------------------------------------------------------------------
# server default 归一化：只做 SQLite 字面量等价，不解析/求值任意表达式
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _ServerDefault:
    kind: str  # none / null / value / expr
    value: str | None = None
    storage: str | None = None  # value 的 SQLite 存储类：text/integer/real/blob

    def describe(self) -> str:
        if self.kind == "none":
            return "无默认值"
        if self.kind == "null":
            return "DEFAULT NULL"
        return repr(self.value)


_DEFAULT_NONE = _ServerDefault("none")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
# SQLite 表达式型默认值：CURRENT_TIME/CURRENT_DATE/CURRENT_TIMESTAMP（含外括号），
# 以及无参的 ``datetime('now')`` / ``date('now')``。仅这几类归为「当前时刻」，
# 其他表达式只按大小写/空白归一后原文比较。
_CURRENT_DATE_RE = re.compile(r"^CURRENT_DATE$", re.I)
_LITERAL_NOW_RE = re.compile(
    r"^(CURRENT_TIME|CURRENT_TIMESTAMP|DATE\(\s*'now'\s*\)|DATETIME\(\s*'now'\s*\))$", re.I
)
_QUOTED_RE = re.compile(r"^'(.*)'$", re.S)


def _strip_outer_parens(text: str) -> str:
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        quote = None
        index = 0
        while index < len(text):
            char = text[index]
            if quote:
                if char == quote:
                    if index + 1 < len(text) and text[index + 1] == quote:
                        index += 2
                        continue
                    quote = None
                index += 1
                continue
            if char in {"'", '"'}:
                quote = char
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and index != len(text) - 1:
                    return text  # 外层括号并不成对包住整体
                if depth < 0:
                    return text
            index += 1
        if quote is not None or depth != 0:
            return text
        text = text[1:-1].strip()
    return text


def _normalize_server_default(
    value: str | None, dialect: str = "sqlite", *, is_pk: bool = False,
    is_boolean: bool = False,
) -> _ServerDefault:
    """把 SQLite 默认值折叠成可比对形式。

    SQLite 在数据/DDL 层用「存储类」比较默认值，因此 ``42`` 与 ``'42'``、
    ``CURRENT_TIMESTAMP`` 与 ``datetime('now')`` 语义相同，需要归一以免无意义
    误拒；其余表达式只与完全相同的写法匹配（大小写/空白归一）。
    """
    if value is None:
        return _DEFAULT_NONE
    text = _strip_outer_parens(str(value))
    if dialect == "postgresql":
        # 0014 stores naive UTC values explicitly on PostgreSQL.
        if re.fullmatch(r"CURRENT_TIMESTAMP\s+AT\s+TIME\s+ZONE\s+'UTC'(?:::text)?", text, re.I):
            return _ServerDefault("expr", "CURRENT_TIMESTAMP")
        if is_pk and re.fullmatch(r"nextval\(.*\)", text, re.I | re.S):
            return _DEFAULT_NONE
        # 只折叠反射为已知类型 cast 的字面量；未知类型/表达式保留差异。
        cast = re.fullmatch(
            r"(?P<literal>'(?:''|[^'])*'|[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|true|false)"
            r"\s*::\s*(?P<type>text|varchar|character varying|integer|bigint|smallint|boolean|real|double precision|numeric)",
            text, re.I | re.S,
        )
        if cast:
            literal, target = cast.group("literal"), cast.group("type").casefold()
            integer_ranges = {"smallint": (-32768, 32767), "integer": (-2147483648, 2147483647),
                              "bigint": (-9223372036854775808, 9223372036854775807)}
            raw = literal[1:-1].replace("''", "'") if literal.startswith("'") else literal
            if literal.startswith("'") and target in {"text", "varchar", "character varying"}:
                text = literal
            elif target in integer_ranges and re.fullmatch(r"[+-]?\d+", raw):
                lower, upper_bound = integer_ranges[target]
                if lower <= int(raw) <= upper_bound:
                    text = literal
            elif is_boolean and target == "boolean" and literal.casefold() in {"true", "false"}:
                text = literal
            elif target in {"real", "double precision", "numeric"} and raw in {"0", "+0", "-0"}:
                # 0013's Float progress default can reflect as '0'::double precision.
                # Exact zero is lossless; arbitrary numeric casts can round/truncate.
                text = literal
        text = _strip_outer_parens(text)
        if text.casefold() == "now()":
            text = "CURRENT_TIMESTAMP"
    # 只对真实 Boolean 列解释 SQL 布尔关键字；引号中的 'FALSE' 仍是文本。
    if is_boolean and text.casefold() in {"false", "true"}:
        return _ServerDefault("value", "1" if text.casefold() == "true" else "0", storage=None)
    upper = text.upper()
    if not text:
        return _DEFAULT_NONE
    if upper == "NULL":
        return _ServerDefault("null")
    quoted = _QUOTED_RE.match(text)
    if quoted:
        inner = quoted.group(1).replace("''", "'")
        # SQLite 默认值的字面量在存储类上比较：'42' 与 42 等价，'42x' 只等于自身。
        if _NUMBER_RE.match(inner):
            return _ServerDefault("value", _normalize_number(inner), storage=None)
        return _ServerDefault("value", inner, storage="text")
    if _NUMBER_RE.match(text):
        return _ServerDefault("value", _normalize_number(text), storage=None)
    if upper.startswith("X'") and upper.endswith("'"):
        return _ServerDefault("value", upper, storage="blob")
    if _CURRENT_DATE_RE.match(text):
        return _ServerDefault("expr", "CURRENT_DATE")
    if _LITERAL_NOW_RE.match(text):
        return _ServerDefault("expr", "CURRENT_TIMESTAMP")
    # 表达式不求值；仅折叠引号外的大小写/空白，字面量内容仍逐字区分。
    pieces = re.split(r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")", text)
    expression = "".join(piece if index % 2 else re.sub(r"\s+", " ", piece).upper()
                         for index, piece in enumerate(pieces)).strip()
    return _ServerDefault("expr", expression)


def _normalize_number(text: str) -> str:
    """数字的 SQLite 数值等价：整数值统一回整数写法（``42`` == ``42.0`` == ``'42'``）。

    存储类只为诊断保留；相等性只看数值/文本本身，因此这里同时把 ``2`` 与 ``2.0``
    折成同一文本。
    """
    try:
        value = float(text)
    except ValueError:  # pragma: no cover - 正则已限制形态
        return text.strip()
    return str(int(value)) if value.is_integer() else repr(value)


def _normalize_index_term(term: str) -> str:
    """索引项归一：只折叠空白与大小写（SQLite 标识符不区分大小写）。"""
    return _normalize_sql_whitespace(term)


def _normalize_sql_whitespace(text: str) -> str:
    """只折叠引号外的 SQL 空白，字符串/引号标识符逐字保留。"""
    pieces = re.split(r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")", text)
    return "".join(piece if index % 2 else re.sub(r"\s+", " ", piece)
                   for index, piece in enumerate(pieces)).strip()


def _table_from_inspector(inspector: sa.Inspector, table: str) -> _Table:
    pk = set(inspector.get_pk_constraint(table).get("constrained_columns") or ())
    columns = {
        c["name"]: _Column(
            name=c["name"],
            type=_normalize_type(str(c["type"])),
            nullable=bool(c.get("nullable", True)),
            primary_key=c["name"] in pk,
            server_default=_normalize_server_default(
                c.get("default"), dialect=inspector.bind.dialect.name, is_pk=c["name"] in pk,
                is_boolean=isinstance(c["type"], sa.Boolean),
            ),
        )
        for c in inspector.get_columns(table)
    }
    sqlite_ondelete = {}
    if inspector.bind.dialect.name == "sqlite":
        # SQLite ALTER ADD COLUMN 的内联 FK 可能被 SQLAlchemy DDL parser 丢失
        # ON DELETE；PRAGMA 才是实际约束权威，不把 SET NULL 降格成 NO ACTION。
        quoted_table = inspector.bind.dialect.identifier_preparer.quote_identifier(table)
        rows = inspector.bind.exec_driver_sql(f"PRAGMA foreign_key_list({quoted_table})").fetchall()
        grouped = {}
        for row in rows:
            grouped.setdefault(row[0], []).append(row)
        for group in grouped.values():
            ordered = sorted(group, key=lambda row: row[1])
            sqlite_ondelete[(tuple(row[3] for row in ordered), ordered[0][2],
                             tuple(row[4] for row in ordered))] = ordered[0][6]
    foreign_keys = {
        _ForeignKey(
            columns=tuple(fk.get("constrained_columns") or ()),
            referred_table=fk.get("referred_table") or "",
            referred_columns=tuple(fk.get("referred_columns") or ()),
            ondelete=_normalize_ondelete(sqlite_ondelete.get(
                (tuple(fk.get("constrained_columns") or ()), fk.get("referred_table") or "",
                 tuple(fk.get("referred_columns") or ())),
                (fk.get("options") or {}).get("ondelete"),
            )),
        )
        for fk in inspector.get_foreign_keys(table)
    }
    uniques = {tuple(uq.get("column_names") or ()) for uq in inspector.get_unique_constraints(table)}
    # 索引单独收集（见 _reflect_business_schema）：反射会丢掉表达式索引。

    return _Table(
        name=table,
        columns=columns,
        foreign_keys=tuple(sorted(foreign_keys, key=repr)),
        uniques=tuple(_Unique(columns=c) for c in sorted(uniques)),
        indexes=(),
    )


_SQLITE_COMMENT_RE = re.compile(r"\s*--[^\n]*")
_INDEX_COLUMNS_RE = re.compile(r"\bON\s+\w+\s*\((?P<columns>.*?)\)(?P<tail>\s+WHERE\s+.+)?$", re.S)


def _inspect_index_columns(inspector: sa.Inspector, table: str) -> set[_Index]:
    """期望基线里的索引形式：只有普通列/多列索引，没有部分或表达式语义。"""
    found: set[_Index] = set()
    for ix in inspector.get_indexes(table):
        if (ix.get("name") or "").startswith(f"{_INTERNAL_PREFIX}autoindex"):
            continue
        options = ix.get("dialect_options") or {}
        if (options.get("sqlite_where") is not None
                or options.get("postgresql_where") is not None
                or ix.get("expressions") or ix.get("duplicates_constraint")):
            continue  # 交给 sqlite_master 解析，避免两处重复报告
        columns = tuple(ix.get("column_names") or ())
        found.add(_Index(columns=columns, unique=bool(ix.get("unique"))))
    return found


def _sqlite_master_indexes(inspector: sa.Inspector, table: str) -> set[_Index]:
    """从 ``sqlite_master.sql`` 解析索引的真实结构。

    SQLAlchemy 反射会**丢弃**表达式索引（只发一条 warning），部分索引也只把
    ``WHERE`` 放进 dialect_options；为了不静默忽略结构差异，这里直接读索引 DDL。
    """
    rows = inspector.bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t AND sql IS NOT NULL"),
        {"t": table},
    ).fetchall()
    found: set[_Index] = set()
    for (sql,) in rows:
        text = _SQLITE_COMMENT_RE.sub("", str(sql)).strip()
        unique = bool(re.match(r"^CREATE\s+UNIQUE\s+INDEX\b", text, re.I))
        match = _INDEX_COLUMNS_RE.search(_normalize_sql_whitespace(text))
        if not match:
            found.add(_Index(columns=(), unique=unique, expressions=(_normalize_sql_whitespace(text),)))
            continue
        terms = tuple(
            _normalize_index_term(term)
            for term in _split_top_level(match.group("columns"))
            if term.strip()
        )
        columns = tuple(term.strip().strip('"') for term in terms if re.fullmatch(r'"?\w+"?', term))
        tail = match.group("tail")
        found.add(
            _Index(
                columns=columns,
                unique=unique,
                where=_normalize_sql_whitespace(tail) if tail else None,
                expressions=() if len(columns) == len(terms) else terms,
            )
        )
    return found


_PREDICATE_TOKEN_RE = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[A-Za-z_][\w$]*|::|<>|!=|<=|>=|\S")


class _PredicateParser:
    """受限 partial WHERE 语法；未知表达式整体保留，绝不删除其 cast/分组。"""

    def __init__(self, tokens: tuple[str, ...]):
        self.tokens, self.position = tokens, 0

    def take(self, token: str) -> bool:
        if self.position < len(self.tokens) and self.tokens[self.position].upper() == token:
            self.position += 1
            return True
        return False

    def require(self, token: str) -> None:
        if not self.take(token):
            raise ValueError("unsupported predicate")

    def boolean(self, operator: str = "OR") -> tuple:
        child = (lambda: self.boolean("AND")) if operator == "OR" else self.primary
        nodes = [child()]
        while self.take(operator):
            nodes.append(child())
        if len(nodes) == 1:
            return nodes[0]
        # 同一运算的冗余括号不改变含义；不重排操作数、不跨 AND/OR 边界。
        flattened = []
        for node in nodes:
            flattened.extend(node[1] if node[0] == operator else (node,))
        return operator, tuple(flattened)

    def primary(self) -> tuple:
        if self.take("NOT"):
            return "NOT", self.primary()
        start = self.position
        try:
            name = self.identifier()
            return self.comparison(name)
        except ValueError:
            self.position = start
        if self.take("("):
            value = self.boolean()
            self.require(")")
            return value
        raise ValueError("unsupported predicate")

    def identifier(self) -> str:
        if self.take("("):
            name = self.identifier()
            self.require(")")
            self.text_cast()
            return name
        if self.position >= len(self.tokens):
            raise ValueError("missing predicate")
        name = self.tokens[self.position]
        if not re.fullmatch(r'[A-Za-z_][\w$]*|"(?:""|[^"])*"', name):
            raise ValueError("unsupported identifier")
        self.position += 1
        self.text_cast()
        return name

    def comparison(self, name: str) -> tuple:
        if self.take("IS"):
            negative = self.take("NOT")
            self.require("NULL")
            return "IS NOT NULL" if negative else "IS NULL", name
        if self.take("IN"):
            self.require("(")
            values = self.literals()
            self.require(")")
            return "IN", name, values
        self.require("=")
        if self.take("ANY"):
            self.require("(")
            values = self.array()
            self.require(")")
            return "IN", name, values
        return "=", name, self.literal()

    def text_cast(self, *, array: bool = False) -> None:
        # 仅 PG 对文本常量的无长度 text/varchar cast 是已知等价。
        if not self.take("::"):
            return
        if self.take("CHARACTER"):
            self.require("VARYING")
        elif not (self.take("TEXT") or self.take("VARCHAR")):
            raise ValueError("unknown cast")
        if array:
            self.require("[")
            self.require("]")

    def literal(self) -> str:
        if self.position >= len(self.tokens):
            raise ValueError("missing literal")
        value = self.tokens[self.position]
        if not re.fullmatch(r"'(?:''|[^'])*'", value, re.S):
            raise ValueError("only string constants are supported")
        self.position += 1
        self.text_cast()
        return value

    def literals(self) -> tuple[str, ...]:
        values = [self.literal()]
        while self.take(","):
            values.append(self.literal())
        return tuple(values)

    def array(self) -> tuple[str, ...]:
        if self.take("("):
            values = self.array()
            self.require(")")
        else:
            self.require("ARRAY")
            self.require("[")
            values = self.literals()
            self.require("]")
        self.text_cast(array=True)
        return values


def _render_predicate(node: tuple, parent_precedence: int = 0) -> str:
    kind = node[0]
    precedence = {"OR": 1, "AND": 2, "NOT": 3}.get(kind, 4)
    if kind in {"AND", "OR"}:
        text = (" " + kind + " ").join(_render_predicate(child, precedence) for child in node[1])
    elif kind == "NOT":
        text = "NOT " + _render_predicate(node[1], precedence)
    elif kind == "IN":
        text = node[1] + " IN (" + ",".join(node[2]) + ")"
    elif kind == "=":
        text = node[1] + " = " + node[2]
    else:
        text = node[1] + " " + kind
    return "(" + text + ")" if precedence < parent_precedence else text


def _normalize_index_predicate(predicate: str) -> str:
    """只归一已知语法等价，保留字面量、未知 cast 和布尔运算优先级。"""
    text = re.sub(r"^\s*WHERE\s+", "", predicate.strip(), flags=re.I)
    tokens = tuple(_PREDICATE_TOKEN_RE.findall(text))
    parser = _PredicateParser(tokens)
    try:
        node = parser.boolean()
        if parser.position != len(tokens):
            raise ValueError("unconsumed predicate")
        return "WHERE " + _render_predicate(node)
    except ValueError:
        return "WHERE " + _normalize_sql_whitespace(text)


def _pg_index_defs(inspector: sa.Inspector, table: str) -> set[_Index]:
    """读实际 indexdef；跳过 PK/UNIQUE 约束自动索引，保留部分索引。"""
    rows = inspector.bind.execute(sa.text(
        "SELECT p.indexname, p.indexdef, "
        "(i.indisprimary OR c.oid IS NOT NULL) AS constraint_owned "
        "FROM pg_indexes p "
        "JOIN pg_namespace n ON n.nspname = p.schemaname "
        "JOIN pg_class k ON k.relname = p.indexname AND k.relnamespace = n.oid "
        "JOIN pg_index i ON i.indexrelid = k.oid "
        "LEFT JOIN pg_constraint c ON c.conindid = i.indexrelid AND c.contype IN ('p','u') "
        "WHERE p.schemaname = 'public' AND p.tablename = :t"
    ), {"t": table}).fetchall()
    found: set[_Index] = set()
    for _name, definition, constraint_owned in rows:
        if constraint_owned:
            continue
        if table == "document_chunk" and _name in _PG_ONLY_INDEXES:
            continue  # Exact engine-specific validation precedes this projection.
        definition = _normalize_sql_whitespace(definition)
        unique = bool(re.match(r"^CREATE UNIQUE INDEX\b", definition, re.I))
        match = re.search(r"\bUSING \w+\s*\((.*)\)(?:\s+WHERE\s+(.+))?$", definition, re.I)
        if not match:
            found.add(_Index((), unique, expressions=(definition,)))
            continue
        # 分离谓词，防贪婪列匹配吃掉 WHERE 中的括号。
        body = definition[definition.upper().index(" USING "):]
        opening = body.index("(")
        depth = 0
        closing = opening
        for offset in range(opening, len(body)):
            depth += (body[offset] == "(") - (body[offset] == ")")
            if depth == 0:
                closing = offset
                break
        terms = tuple(_normalize_index_term(t) for t in _split_top_level(body[opening + 1:closing]))
        columns = tuple(t.strip('"') for t in terms if re.fullmatch(r'"?\w+"?', t))
        tail = body[closing + 1:].strip()
        found.add(_Index(columns, unique,
                         _normalize_index_predicate(tail) if tail else None,
                         () if len(columns) == len(terms) else terms))
    return found


_PG_ONLY_COLUMNS = {"embedding_vec": "vector(256)", "search_tsv": "tsvector"}
_PG_ONLY_INDEXES = {
    "ix_chunk_vec_hnsw": ("hnsw", "embedding_vec vector_cosine_ops"),
    "ix_chunk_search_tsv": ("gin", "search_tsv"),
}


def _check_pg_only(inspector: sa.Inspector, names: list[str]) -> None:
    if "document_chunk" not in names:
        return
    connection = inspector.bind
    pg = connection.dialect.name == "postgresql"
    if not pg:
        cols = {c["name"] for c in inspector.get_columns("document_chunk")}
        indexes = {i["name"] for i in inspector.get_indexes("document_chunk")}
        extras = (cols & _PG_ONLY_COLUMNS.keys()) | (indexes & _PG_ONLY_INDEXES.keys())
        if extras:
            raise SchemaMismatchError([f"SQLite contains PostgreSQL-only objects: {sorted(extras)}"])
        return
    versions = connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalars().all() if _VERSION_TABLE in inspector.get_table_names() else []
    required = any(v in {REV_0011, REV_0012, REV_0013, REV_0014, REV_0015} for v in versions) or "retrieval_ticket_use" in names
    cols = dict(connection.execute(sa.text(
        "SELECT a.attname, format_type(a.atttypid,a.atttypmod) FROM pg_attribute a "
        "WHERE a.attrelid='document_chunk'::regclass AND a.attnum>0 AND NOT a.attisdropped"
    )).all())
    indexes = dict(connection.execute(sa.text(
        "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' AND tablename='document_chunk'"
    )).all())
    if not required:
        extras = (cols.keys() & _PG_ONLY_COLUMNS.keys()) | (indexes.keys() & _PG_ONLY_INDEXES.keys())
        if extras:
            raise SchemaMismatchError([f"Unexpected PostgreSQL-only objects before 0011: {sorted(extras)}"])
        return
    errors = []
    for name, expected in _PG_ONLY_COLUMNS.items():
        if cols.get(name) != expected:
            errors.append(f"document_chunk.{name}: expected {expected}, got {cols.get(name)}")
    for name, (method, column) in _PG_ONLY_INDEXES.items():
        definition = " ".join(indexes.get(name, "").replace('"', '').split())
        expected = f"CREATE INDEX {name} ON public.document_chunk USING {method} ({column})"
        if name == "ix_chunk_vec_hnsw":
            match = re.fullmatch(re.escape(expected) + r" WITH \((.*)\)", definition)
            options = {s.strip().replace("'", "").replace(" ", "") for s in match[1].split(",")} if match else set()
            valid = options == {"m=16", "ef_construction=64"}
        else:
            valid = definition == expected
        if not valid:
            errors.append(f"Missing or drifted PostgreSQL index {name}")
    if errors:
        raise SchemaMismatchError(errors)


def _reflect_business_schema(inspector: sa.Inspector) -> _Schema:
    names = [
        n for n in inspector.get_table_names() if not n.startswith(_INTERNAL_PREFIX) and n != _VERSION_TABLE
    ]
    _check_pg_only(inspector, names)
    tables = {}
    for name in names:
        table = _table_from_inspector(inspector, name)
        if inspector.bind.dialect.name == "postgresql":
            reflected = set()
            from_sql = _pg_index_defs(inspector, name)
        else:
            reflected = _inspect_index_columns(inspector, name)
            from_sql = _sqlite_master_indexes(inspector, name)
        tables[name] = _Table(
            name=table.name,
            columns={k: v for k, v in table.columns.items() if not (name == "document_chunk" and inspector.bind.dialect.name == "postgresql" and k in _PG_ONLY_COLUMNS)},
            foreign_keys=table.foreign_keys,
            uniques=table.uniques,
            indexes=tuple(sorted(reflected | from_sql, key=repr)),
        )
    return _Schema(tables=tables)


# ---------------------------------------------------------------------------
# 静态 DDL 解析：冻结 revision 的期望基线
# ---------------------------------------------------------------------------
_CREATE_TABLE_RE = re.compile(r'^CREATE TABLE\s+"?(?P<name>\w+)"?\s*\((?P<body>.*)\)\s*$', re.S)
_CREATE_INDEX_RE = re.compile(
    r"^CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?P<name>[\w\" ]+?)\s+ON\s+"
    r"(?P<table>\w+)\s*\((?P<columns>.*?)\)(?P<tail>\s+WHERE\s+.+)?$",
    re.S,
)
_CONSTRAINT_PREFIX_RE = re.compile(
    r"^(CONSTRAINT\s+\"?\w+\"?\s+)?"
    r"(PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK)\b",
    re.I,
)
_COLUMN_NAME_RE = re.compile(r'^"?(?P<name>[^"\s]+)"?\s+(?P<type>.*)$', re.S)
_ON_DELETE_RE = re.compile(r"\bON\s+DELETE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION)", re.I)


def _split_top_level(body: str) -> list[str]:
    """按顶层逗号切分 DDL 主体（只按括号深度，忽略字符串字面量里的逗号）。"""
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    current: list[str] = []
    for char in body:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char == "'":
            quote = char
            current.append(char)
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def _simple_columns(text: str) -> tuple[str, ...]:
    return tuple(
        item.strip().strip('"') for item in text.split(",") if item.strip()
    )


def _column_default_literal(remainder: str, upper: str) -> str | None:
    """从列定义原文里取出 ``DEFAULT`` 后面的那一段（到下一个约束关键字为止）。

    只处理本 revision 会输出的形态（单字面量/``CURRENT_TIMESTAMP``/括号表达式），
    不解析 SQL 语法树。
    """
    start = upper.find("DEFAULT")
    if start == -1:
        return None
    rest = remainder[start + len("DEFAULT"):]
    rest_upper = upper[start + len("DEFAULT"):]
    end = len(rest)
    depth = 0
    quote = False
    index = 0
    keywords = ("NOT NULL", "PRIMARY KEY", "UNIQUE", "CONSTRAINT")
    while index < len(rest):
        char = rest[index]
        if quote:
            if char == "'":
                quote = False
            index += 1
            continue
        if char == "'":
            quote = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0:
            for keyword in keywords:
                if rest_upper.startswith(keyword, index):
                    end = index
                    break
            if end == index:
                break
        index += 1
    return rest[:end].strip() or None


class _DdlParser:
    """把冻结 revision 的 ``CREATE TABLE`` / ``CREATE INDEX`` 解析成结构描述。

    只解析本 revision 自己输出的受限语法（``CONSTRAINT <name> FOREIGN KEY ...``、
    ``UNIQUE (...)``、行内 ``PRIMARY KEY`` 等），不是通用 SQL 解析器。
    """

    def __init__(self) -> None:
        self.tables: dict[str, dict] = {}
        self.indexes: list[tuple[str, _Index]] = []

    def feed(self, statement: str) -> None:
        text = _normalize_sql_whitespace(statement)
        index_match = _CREATE_INDEX_RE.match(text)
        if index_match:
            terms = tuple(
                _normalize_index_term(term)
                for term in _split_top_level(index_match.group("columns"))
            )
            columns = tuple(term.strip().strip('"') for term in terms if re.fullmatch(r'"?\w+"?', term))
            tail = index_match.group("tail")
            self.indexes.append(
                (
                    index_match.group("table"),
                    _Index(
                        columns=columns,
                        unique=bool(index_match.group("unique")),
                        where=_normalize_sql_whitespace(tail) if tail else None,
                        expressions=() if len(columns) == len(terms) else terms,
                    ),
                )
            )
            return
        table_match = _CREATE_TABLE_RE.match(statement.strip())
        if not table_match:
            return
        name = table_match.group("name")
        table = {"columns": {}, "foreign_keys": [], "uniques": [], "primary_keys": set()}
        for item in _split_top_level(table_match.group("body")):
            constraint = _CONSTRAINT_PREFIX_RE.match(item)
            if constraint:
                kind = constraint.group(2).upper()
                rest = item[constraint.end():].strip()
                if kind == "UNIQUE":
                    table["uniques"].append(_simple_columns(rest.strip("() ")))
                elif kind == "PRIMARY KEY":
                    # 表级主键（如 ``PRIMARY KEY ("key")``）标记对应列。
                    for column in _simple_columns(rest.strip().strip("() ")):
                        table.setdefault("primary_keys", set()).add(column)
                elif kind == "FOREIGN KEY":
                    columns_text, _, target = rest.partition("REFERENCES")
                    columns = _simple_columns(columns_text.strip().strip("() "))
                    target_table, _, target_body = target.strip().partition("(")
                    referred = _simple_columns(target_body.split(")")[0])
                    ondelete = _ON_DELETE_RE.search(target_body)
                    table["foreign_keys"].append(
                        _ForeignKey(
                            columns=columns,
                            referred_table=target_table.strip().strip('"'),
                            referred_columns=referred,
                            ondelete=_normalize_ondelete(
                                ondelete.group(1).replace("  ", " ") if ondelete else None
                            ),
                        )
                    )
                continue
            column_match = _COLUMN_NAME_RE.match(item)
            if not column_match:
                continue
            column_name = column_match.group("name")
            remainder = column_match.group("type")
            # 类型 = 第一个约束关键字之前的全部原文；按大写副本定位，再按同一
            # 下标切原文（保留 DOUBLE PRECISION 这类含空格类型的确切写法）。
            upper = remainder.upper()
            cut = len(remainder)
            for keyword in ("NOT NULL", "PRIMARY KEY", "UNIQUE", "DEFAULT", "CONSTRAINT"):
                index = upper.find(keyword)
                if index != -1:
                    cut = min(cut, index)
            table["columns"][column_name] = _Column(
                name=column_name,
                type=_normalize_type(remainder[:cut]),
                nullable="NOT NULL" not in upper,
                primary_key=bool(re.search(r"\bPRIMARY\s+KEY\b", remainder, re.I)),
                server_default=_normalize_server_default(
                    _column_default_literal(remainder, upper),
                    is_boolean=_normalize_type(remainder[:cut]) == "BOOLEAN",
                ),
            )
        self.tables[name] = table

    def schema(self) -> _Schema:
        tables: dict[str, _Table] = {}
        for name, raw in self.tables.items():
            own_indexes = [index for table, index in self.indexes if table == name]
            columns = {
                column_name: _Column(
                    name=column.name,
                    type=column.type,
                    nullable=column.nullable,
                    primary_key=column.primary_key or column_name in raw["primary_keys"],
                    server_default=column.server_default,
                )
                for column_name, column in raw["columns"].items()
            }
            tables[name] = _Table(
                name=name,
                columns=columns,
                foreign_keys=tuple(sorted(raw["foreign_keys"], key=repr)),
                uniques=tuple(_Unique(columns=c) for c in sorted(raw["uniques"])),
                indexes=tuple(sorted(own_indexes, key=repr)),
            )
        return _Schema(tables=tables)

# ---------------------------------------------------------------------------
# Alembic 配置：从不读取 .env / alembic.ini / 应用默认 URL
# ---------------------------------------------------------------------------
def _build_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(_LAYOUT_DIR))
    return config


def _assert_layout() -> None:
    script = ScriptDirectory.from_config(_build_config())
    heads = script.get_heads()
    if heads != [HEAD_REVISION]:
        raise UnsupportedRevisionError(f"迁移脚本 head 异常：{heads}")
    # 链必须恰好是 baseline → 0002 → 0003 → 0004 → head（线性、无分支、无额外 revision）。
    chain: list[str] = []
    current = script.get_revision(HEAD_REVISION)
    while current is not None:
        chain.append(current.revision)
        if current.down_revision is None:
            break
        current = script.get_revision(current.down_revision)
    if any(len(rev) > 32 for rev in chain):
        raise UnsupportedRevisionError("revision exceeds VARCHAR(32)")
    if chain != [HEAD_REVISION, REV_0014, REV_0013, REV_0012, REV_0011, REV_0010, REV_0009, REV_0008, REV_0007, REV_0006, REV_0005, REV_0004, REV_0003, MID_REVISION, BASELINE_REVISION]:
        raise UnsupportedRevisionError(f"迁移脚本链异常：{chain}")


_FROZEN: _Schema | None = None
_MID: _Schema | None = None
_REV_0003: _Schema | None = None
_REV_0004: _Schema | None = None
_REV_0005: _Schema | None = None
_REV_0006: _Schema | None = None
_REV_0007: _Schema | None = None
_REV_0008: _Schema | None = None
_REV_0009: _Schema | None = None
_REV_0010: _Schema | None = None
_REV_0011: _Schema | None = None
_REV_0012: _Schema | None = None
_REV_0013: _Schema | None = None
_REV_0014: _Schema | None = None
_HEAD: _Schema | None = None


def _collect_statements() -> list[str]:
    """离线收集冻结 revision 的 DDL 文本（只生成字符串，不连接、不执行）。"""
    _assert_layout()
    output = io.StringIO()
    context = MigrationContext.configure(
        url=_OFFLINE_URL, opts={"as_sql": True, "output_buffer": output}
    )
    with Operations.context(context):
        _baseline_module().upgrade()
    return [part.strip() for part in output.getvalue().split(";") if part.strip()]


def _baseline_module():
    script = ScriptDirectory.from_config(_build_config())
    return script.get_revision(BASELINE_REVISION).module


def _frozen_schema() -> _Schema:
    """从冻结 revision 的静态 DDL 得到期望基线（不执行、不读 Base.metadata）。"""
    global _FROZEN
    if _FROZEN is None:
        parser = _DdlParser()
        for statement in _collect_statements():
            parser.feed(statement)
        _FROZEN = parser.schema()
    return _FROZEN


def _reference_schema(target: str) -> _Schema:
    """显式私有参考连接：在进程私有内存库上运行已批准链到 ``target`` 后反射期望结构。

    只用于推导当前 head 的期望 schema（避免扩展受限 DDL parser 解析 batch SQL）。
    不读业务库、不读 .env、不引用默认 engine；内存库用完即 dispose。只运行冻结链
    上的 revision（``_assert_layout`` 已校验链恰为 baseline→head）。
    """
    engine = sa.create_engine(_OFFLINE_URL)  # sqlite:// 进程私有内存库
    try:
        with engine.connect() as connection:
            config = _build_config()
            _attach(config, connection)
            with connection.begin():
                command.upgrade(config, target)
            inspector = sa.inspect(connection)
            return _reflect_business_schema(inspector)
    finally:
        engine.dispose()


def _mid_schema() -> _Schema:
    """0002 的期望结构：用于严格识别「已有 0002 数据」的库后再升级（懒加载缓存）。"""
    global _MID
    if _MID is None:
        _MID = _reference_schema(MID_REVISION)
    return _MID


def _rev_0003_schema() -> _Schema:
    """0003 的期望结构：严格识别「已有 0003 数据」的库后再升级（懒加载缓存）。"""
    global _REV_0003
    if _REV_0003 is None:
        _REV_0003 = _reference_schema(REV_0003)
    return _REV_0003


def _rev_0004_schema() -> _Schema:
    """0004 的期望结构：严格识别「已有 0004 数据」的库后再升级（懒加载缓存）。"""
    global _REV_0004
    if _REV_0004 is None:
        _REV_0004 = _reference_schema(REV_0004)
    return _REV_0004


def _rev_0005_schema() -> _Schema:
    """0005 的期望结构：严格识别既有 0005 库后再升级（懒加载缓存）。"""
    global _REV_0005
    if _REV_0005 is None:
        _REV_0005 = _reference_schema(REV_0005)
    return _REV_0005


def _rev_0006_schema() -> _Schema:
    """0006 的期望结构：严格识别既有 0006 库后再升级（懒加载缓存）。"""
    global _REV_0006
    if _REV_0006 is None:
        _REV_0006 = _reference_schema(REV_0006)
    return _REV_0006


def _rev_0007_schema() -> _Schema:
    global _REV_0007
    if _REV_0007 is None:
        _REV_0007 = _reference_schema(REV_0007)
    return _REV_0007


def _rev_0008_schema() -> _Schema:
    global _REV_0008
    if _REV_0008 is None:
        _REV_0008 = _reference_schema(REV_0008)
    return _REV_0008


def _rev_0009_schema() -> _Schema:
    global _REV_0009
    if _REV_0009 is None:
        _REV_0009 = _reference_schema(REV_0009)
    return _REV_0009


def _rev_0010_schema() -> _Schema:
    global _REV_0010
    if _REV_0010 is None:
        _REV_0010 = _reference_schema(REV_0010)
    return _REV_0010


def _rev_0011_schema() -> _Schema:
    global _REV_0011
    if _REV_0011 is None:
        _REV_0011 = _reference_schema(REV_0011)
    return _REV_0011


def _rev_0012_schema() -> _Schema:
    global _REV_0012
    if _REV_0012 is None:
        _REV_0012 = _reference_schema(REV_0012)
    return _REV_0012


def _rev_0013_schema() -> _Schema:
    global _REV_0013
    if _REV_0013 is None:
        _REV_0013 = _reference_schema(REV_0013)
    return _REV_0013


def _rev_0014_schema() -> _Schema:
    global _REV_0014
    if _REV_0014 is None:
        _REV_0014 = _reference_schema(REV_0014)
    return _REV_0014


def _check_community_constraints(inspector, revision):
    module = ScriptDirectory.from_config(_build_config()).get_revision(REV_0015).module
    return module.check_constraints(inspector, revision == REV_0015)


def _head_schema() -> _Schema:
    """当前 head 的期望结构（懒加载缓存；导入期不创建任何 engine）。"""
    global _HEAD
    if _HEAD is None:
        _HEAD = _reference_schema(HEAD_REVISION)
    return _HEAD


# ---------------------------------------------------------------------------
# 版本表检查
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _VersionState:
    kind: str  # missing / valid / unknown / malformed
    revision: str | None = None
    detail: str | None = None


def _expected_version_table() -> sa.Table:
    """正常 Alembic 版本表的期望结构，由 Alembic 自己的构造器给出。

    Alembic 规定版本表就是「名为 ``alembic_version``、含一个字符串列
    ``version_num``」，默认实现是 ``VARCHAR(32) NOT NULL`` + 单列主键。
    直接取用可避免把期望形态硬编码在比较逻辑里。
    """
    return DefaultImpl.version_table_impl(
        object.__new__(DefaultImpl),  # 只用纯构造函数，不接触 dialect/连接
        version_table=_VERSION_TABLE,
        version_table_schema=None,
        version_table_pk=True,
    )


def _check_version_table_shape(inspector: sa.Inspector) -> str | None:
    """版本表必须是正常 Alembic 形态；只报告结构，不回显行值。

    形态异常统一返回 "版本表形态未知"：主键/唯一性/列类型的具体细节属于原始 DDL，
    不把它当成可展示的诊断文本，只用于内部判定。
    """
    expected = _expected_version_table()
    columns = {c.name: c for c in expected.columns}
    actual = _table_from_inspector(inspector, _VERSION_TABLE)
    problems = _diff_table(
        _Table(
            name=_VERSION_TABLE,
            columns={
                name: _Column(
                    name=name,
                    type=_normalize_type(str(column.type)),
                    nullable=bool(column.nullable),
                    primary_key=bool(column.primary_key),
                )
                for name, column in columns.items()
            },
            foreign_keys=(),
            uniques=(),
            indexes=(),
        ),
        actual,
    )
    # 版本表不应有任何唯一约束/索引/外键：正常 Alembic 表只有主键。
    for shape in actual.uniques:
        problems.append(f"{_VERSION_TABLE} 多余唯一约束 {','.join(shape.columns)}")
    for shape in actual.indexes:
        problems.append(f"{_VERSION_TABLE} 多余索引 {_describe_index(shape)}")
    for shape in actual.foreign_keys:
        problems.append(f"{_VERSION_TABLE} 多余外键 {','.join(shape.columns)}")
    if (inspector.bind.dialect.name == "sqlite"
            and _version_table_ddl(inspector) != _expected_version_table_ddl()):
        problems.append("版本表 DDL 与正常 Alembic 表不同（约束/默认值/类型等）")
    return "版本表形态未知" if problems else None


def _version_table_ddl(inspector: sa.Inspector) -> str | None:
    row = inspector.bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"),
        {"t": _VERSION_TABLE},
    ).fetchone()
    return _canonical_ddl(row[0]) if row and row[0] else None


def _expected_version_table_ddl() -> str:
    """正常 Alembic 版本表的实际 DDL（与实际产物同一条编译路径）。"""
    from sqlalchemy.dialects import sqlite
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(_expected_version_table()).compile(dialect=sqlite.dialect()))
    return _canonical_ddl(ddl)


def _canonical_ddl(text: str) -> str:
    """DDL 归一：去注释/括号外空白/引号差异，保留列与约束的真实文本。"""
    plain = _SQLITE_COMMENT_RE.sub("", str(text))
    return re.sub(r'\s*([(),])\s*', r"\1", " ".join(plain.split())).replace('"', "").upper()


def _read_version(inspector: sa.Inspector, known: tuple[str, ...]) -> _VersionState:
    if _VERSION_TABLE not in inspector.get_table_names():
        return _VersionState("missing")
    shape = _check_version_table_shape(inspector)
    if shape:
        return _VersionState("malformed", detail=f"alembic_version 形态未知（{shape}）")
    rows = inspector.bind.execute(sa.text(f'SELECT version_num FROM "{_VERSION_TABLE}"')).fetchall()
    if len(rows) != 1:
        return _VersionState("malformed", detail=f"alembic_version 有 {len(rows)} 行")
    value = rows[0][0]
    if not isinstance(value, str) or not value.strip():
        return _VersionState("malformed", detail="alembic_version 值不是非空字符串")
    if value not in known:
        return _VersionState("unknown", revision=value)
    return _VersionState("valid", revision=value)


def _trigger_names(inspector: sa.Inspector) -> list[str]:
    if inspector.bind.dialect.name == "postgresql":
        rows = inspector.bind.execute(sa.text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).fetchall()
        return sorted(row[0] for row in rows)
    rows = inspector.bind.execute(
        sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    ).fetchall()
    return sorted(row[0] for row in rows)


def _extra_objects(inspector: sa.Inspector) -> list[str]:
    problems = []
    views = list(inspector.get_view_names())
    if views:
        problems.append(f"存在视图 {views}")
    triggers = _trigger_names(inspector)
    if triggers:
        problems.append(f"存在触发器 {triggers}")
    return problems


# ---------------------------------------------------------------------------
# 差异比较
# ---------------------------------------------------------------------------
def _fk_key(fk: _ForeignKey) -> tuple:
    return (fk.columns, fk.referred_table, fk.referred_columns, _normalize_ondelete(fk.ondelete))


def _diff_table(expected: _Table, actual: _Table) -> list[str]:
    problems: list[str] = []
    missing = sorted(set(expected.columns) - set(actual.columns))
    extra = sorted(set(actual.columns) - set(expected.columns))
    for name in missing:
        problems.append(f"{expected.name}.{name} 缺失")
    for name in extra:
        problems.append(f"{expected.name}.{name} 多余")
    for name in sorted(set(expected.columns) & set(actual.columns)):
        want, got = expected.columns[name], actual.columns[name]
        if want.type != got.type:
            problems.append(f"{expected.name}.{name} 类型 {got.type} != {want.type}")
        if want.nullable != got.nullable:
            problems.append(f"{expected.name}.{name} nullable {got.nullable} != {want.nullable}")
        if want.primary_key != got.primary_key:
            problems.append(f"{expected.name}.{name} 主键不符")
        want_default = want.server_default or _DEFAULT_NONE
        got_default = got.server_default or _DEFAULT_NONE
        if want_default != got_default:
            problems.append(
                f"{expected.name}.{name} 默认值 {got_default.describe()} != {want_default.describe()}"
            )

    want_fk = {_fk_key(fk) for fk in expected.foreign_keys}
    got_fk = {_fk_key(fk) for fk in actual.foreign_keys}
    for columns, table, ref_columns, ondelete in sorted(want_fk - got_fk, key=repr):
        problems.append(
            f"{expected.name} 外键 {','.join(columns)}->{table}({','.join(ref_columns)}) "
            f"ON DELETE {ondelete or 'NO ACTION'} 缺失或不同"
        )
    for columns, table, ref_columns, ondelete in sorted(got_fk - want_fk, key=repr):
        problems.append(
            f"{expected.name} 外键 {','.join(columns)}->{table}({','.join(ref_columns)}) "
            f"ON DELETE {ondelete or 'NO ACTION'} 多余"
        )

    want_uq = set(expected.uniques)
    got_uq = set(actual.uniques)
    for unique in sorted(want_uq - got_uq):
        problems.append(f"{expected.name} 唯一约束 {','.join(unique.columns)} 缺失")
    for unique in sorted(got_uq - want_uq):
        problems.append(f"{expected.name} 唯一约束 {','.join(unique.columns)} 多余")

    def normalized_index(index: _Index) -> _Index:
        return _Index(index.columns, index.unique,
                      _normalize_index_predicate(index.where) if index.where else None,
                      index.expressions)

    want_ix = {normalized_index(index) for index in expected.indexes}
    got_ix = {normalized_index(index) for index in actual.indexes}
    for index in sorted(want_ix - got_ix, key=repr):
        problems.append(f"{expected.name} 索引 {_describe_index(index)} 缺失")
    for index in sorted(got_ix - want_ix, key=repr):
        problems.append(f"{expected.name} 索引 {_describe_index(index)} 多余或结构不同")
    return problems


def _describe_index(index: _Index) -> str:
    text = f"({','.join(index.columns)}, unique={index.unique})"
    if index.expressions:
        text += f" 表达式={index.expressions}"
    if index.where:
        text += f" 部分索引 {index.where}"
    return text


def _compare(expected: _Schema, actual: _Schema) -> list[str]:
    problems: list[str] = []
    for name in sorted(set(expected.tables) - set(actual.tables)):
        problems.append(f"缺少表 {name}")
    for name in sorted(set(actual.tables) - set(expected.tables)):
        problems.append(f"多余表 {name}")
    for name in sorted(set(expected.tables) & set(actual.tables)):
        problems.extend(_diff_table(expected.tables[name], actual.tables[name]))
    return problems


# ---------------------------------------------------------------------------
# 执行入口
# ---------------------------------------------------------------------------
def _attach(config: Config, connection: sa.Connection) -> None:
    config.attributes["connection"] = connection


def _end_read_transaction(connection: sa.Connection) -> None:
    """结束检查阶段由反射 autobegin 的只读事务（不含任何写入）。

    调用者事务在入口已被拒绝，因此此刻 ``in_transaction()`` 只可能是本模块自己
    触发的；若 DBAPI 尚未真正 BEGIN（SQLite/Python 驱动即如此），直接清掉
    SQLAlchemy 的事务状态，不给写入分支留下嵌套 begin 冲突。
    """
    if not connection.in_transaction():
        return
    if connection.dialect.name == "postgresql":
        connection.rollback()
        return
    if not connection.connection.dbapi_connection.in_transaction:
        connection._transaction = None  # noqa: SLF001 - 驱动未开启真实事务，无需发出 SQL
        return
    connection.rollback()


def _run_upgrade_to(connection: sa.Connection, target: str) -> None:
    config = _build_config()
    _attach(config, connection)
    # 事务由本模块独占：Connection 上的事务一定是我们自己 autobegin 的
    # （调用者已有事务在入口被拒绝），所以提交的只会是本次建表/升级/版本行。
    with connection.begin():
        command.upgrade(config, target)


def _run_stamp(connection: sa.Connection) -> None:
    config = _build_config()
    _attach(config, connection)
    # purge=True：只允许产生单行基线版本记录（未知/多行形态在之前已被拒绝）。
    with connection.begin():
        command.stamp(config, BASELINE_REVISION, purge=True)


def ensure_baseline(connection: sa.Connection) -> MigrationResult:
    """确保 ``connection`` 指向的库处于冻结基线，且只做必需的最小写入。

    分支（先完整检查再决定；任何拒绝路径都不写 schema 或行）：

    * 空库（无业务表/视图/触发器）→ 执行冻结 revision，``created``；
    * 恰好 26 张业务表且无版本表 → 结构全匹配才 stamp，``adopted``；
    * 已有基线 revision 且结构匹配 → 不写入，``unchanged``；
    * 其余：未知/畸形 revision（含版本表形态未知）、缺表/多表、结构漂移、
      视图或触发器 → ``UnsupportedRevisionError`` / ``SchemaMismatchError``。

    事务所有权：调用者的 Connection 上不允许存在已开启的事务
    （``ActiveTransactionError``，在检查前拒绝，绝不提交/回滚调用者写入）。
    本模块只读时不给调用者留下已开启事务；需要写入时自己开事务并提交。
    """
    if isinstance(connection, (str, bytes)) or isinstance(connection, sa.Engine):
        raise TypeError(
            "ensure_baseline 需要一个显式创建的 sqlalchemy Connection，"
            f"实际收到 {type(connection).__name__}"
        )
    dialect = getattr(getattr(connection, "dialect", None), "name", None)
    if dialect not in ("sqlite", "postgresql"):
        raise UnsupportedDialectError(
            f"当前方言 {dialect!r} 尚未验证；迁移核心只支持 SQLite/PostgreSQL"
        )
    if not isinstance(connection, sa.Connection):
        raise TypeError(
            "ensure_baseline 需要一个显式创建的 sqlalchemy Connection，"
            f"实际收到 {type(connection).__name__}"
        )
    return _ensure_baseline_on(connection)


def _ensure_baseline_on(connection: sa.Connection) -> MigrationResult:
    """事务门禁 + 只读检查；写入分支自己开事务。

    只读检查会让 SQLAlchemy autobegin 一个读事务（``Connection.in_transaction()``
    变成 True，但 DBAPI 尚未真正 BEGIN，也没有提交语义）。为了让调用者拿到一个
    「没有活动事务」的连接，只读阶段的隐式事务由本模块 ``rollback`` 掉——它不包含
    任何写入，所以这不是提交/回滚调用者的数据。
    """
    if connection.in_transaction():
        # 不能替调用者提交已有写入；也不能在检查中途 rollback 掉它们。
        raise ActiveTransactionError(
            "调用者的连接上已有未提交事务；请在提交或回滚后，"
            "用没有活动事务的显式 Connection 调用 ensure_baseline"
        )
    return _admit(connection, _frozen_schema())


def _admit(connection: sa.Connection, expected: _Schema) -> MigrationResult:
    inspector = sa.inspect(connection)
    try:
        result = _check_and_apply(connection, inspector, expected)
    except BaseException:
        # 只回滚本模块自己 autobegin 的只读事务；调用者事务在入口已被拒绝。
        if connection.in_transaction():
            _end_read_transaction(connection)
        raise
    if connection.in_transaction():
        _end_read_transaction(connection)
    return result


def _check_and_apply(
    connection: sa.Connection, inspector: sa.Inspector, expected: _Schema
) -> MigrationResult:
    actual = _reflect_business_schema(inspector)
    extra = _extra_objects(inspector)

    if not actual.tables:
        # 空库：唯一允许真实建表的路径。残留的版本表（0 行或非预期形态）
        # 属于「部分库」，必须先拒绝而不是覆盖。
        remaining = [n for n in inspector.get_table_names() if n != _VERSION_TABLE]
        if remaining:
            raise SchemaMismatchError([f"存在未知表 {sorted(remaining)}"])
        version = _read_version(inspector, (BASELINE_REVISION,)) if _VERSION_TABLE in inspector.get_table_names() else None
        if version is not None and version.kind != "malformed":
            raise UnsupportedRevisionError(
                f"存在空的版本表但没有任何业务表（{version.kind}）；拒绝自动重建"
            )
        if version is not None:
            raise UnsupportedRevisionError(f"alembic_version 不可识别：{version.detail}")
        if extra:
            raise SchemaMismatchError(extra)
        # 检查阶段的只读 autobegin 必须先结束，写入分支才能自己开事务。
        _end_read_transaction(connection)
        _run_upgrade_to(connection, BASELINE_REVISION)
        rebuilt_inspector = sa.inspect(connection)
        rebuilt_inspector.clear_cache()  # 刚写入的 schema 不在旧反射快照里
        rebuilt = _reflect_business_schema(rebuilt_inspector)
        drift = _compare(expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="基线创建后结构仍与冻结基线不一致")
        return MigrationResult(action="created", revision=BASELINE_REVISION, tables=len(rebuilt.tables))

    version = _read_version(inspector, (BASELINE_REVISION,))
    if version.kind == "unknown":
        raise UnsupportedRevisionError(
            f"数据库 revision {version.revision!r} 不是已知基线 {BASELINE_REVISION!r}；拒绝自动变更"
        )
    if version.kind == "malformed":
        raise UnsupportedRevisionError(f"alembic_version 不可识别：{version.detail}")

    # 已有业务表：必须先完整匹配，才可能是 adopted 或 unchanged；否则零写入拒绝。
    problems = extra + _compare(expected, actual)
    if problems:
        raise SchemaMismatchError(problems)

    if version.kind == "valid":
        return MigrationResult(action="unchanged", revision=BASELINE_REVISION, tables=len(actual.tables))

    _end_read_transaction(connection)
    _run_stamp(connection)
    return MigrationResult(action="adopted", revision=BASELINE_REVISION, tables=len(actual.tables))


# ---------------------------------------------------------------------------
# B03-01：版本链 head 入口
# ---------------------------------------------------------------------------
def ensure_current(connection: sa.Connection) -> MigrationResult:
    """确保 ``connection`` 指向的库处于当前支持 head（``HEAD_REVISION``）。

    分支（先完整检查再决定；任何拒绝路径都不写 schema 或行）：

    * 空库（无业务表/视图/触发器）→ 执行 0001→head，``created``；
    * 无版本表且结构精确匹配冻结 0001 → 先 stamp 0001（adopt）再升级到 head，``adopted``；
    * 已知 0001 且结构精确 → 升级 head，``upgraded``；
    * 已知 0002 且结构精确 → 升级 head，``upgraded``；
    * 已知 0003 且结构精确 → 升级 head，``upgraded``；
    * 已知 0004 且结构精确 → 升级 head，``upgraded``；
    * 当前 head 且结构精确 → 不写入，``unchanged``；
    * 无版本但结构已等于当前 head → **不**自动 stamp，``SchemaMismatchError``；
    * 未知/畸形 revision、任一已知 version 下的漂移/多余对象（视图/触发器/未知表）
      → ``UnsupportedRevisionError`` / ``SchemaMismatchError``，零写入。

    事务所有权与 ``ensure_baseline`` 完全一致：调用者已有未提交事务时在检查前拒绝
    （``ActiveTransactionError``）；只读检查的隐式事务由本模块结束，写入分支自己开
    事务并提交。期望 head 结构来自显式私有参考连接（不读业务正文/默认 engine/.env）。
    """
    if isinstance(connection, (str, bytes)) or isinstance(connection, sa.Engine):
        raise TypeError(
            "ensure_current 需要一个显式创建的 sqlalchemy Connection，"
            f"实际收到 {type(connection).__name__}"
        )
    dialect = getattr(getattr(connection, "dialect", None), "name", None)
    if dialect not in ("sqlite", "postgresql"):
        raise UnsupportedDialectError(
            f"当前方言 {dialect!r} 尚未验证；迁移核心只支持 SQLite/PostgreSQL"
        )
    if not isinstance(connection, sa.Connection):
        raise TypeError(
            "ensure_current 需要一个显式创建的 sqlalchemy Connection，"
            f"实际收到 {type(connection).__name__}"
        )
    if connection.in_transaction():
        raise ActiveTransactionError(
            "调用者的连接上已有未提交事务；请在提交或回滚后，"
            "用没有活动事务的显式 Connection 调用 ensure_current"
        )
    return _admit_current(connection)


def _admit_current(connection: sa.Connection) -> MigrationResult:
    inspector = sa.inspect(connection)
    try:
        result = _check_and_apply_current(connection, inspector)
    except BaseException:
        if connection.in_transaction():
            _end_read_transaction(connection)
        raise
    if connection.in_transaction():
        _end_read_transaction(connection)
    return result


def _reflect_after_write(connection: sa.Connection) -> _Schema:
    inspector = sa.inspect(connection)
    inspector.clear_cache()  # 刚写入的 schema 不在旧反射快照里
    return _reflect_business_schema(inspector)


def _check_and_apply_current(connection: sa.Connection, inspector: sa.Inspector) -> MigrationResult:
    actual = _reflect_business_schema(inspector)
    extra = _extra_objects(inspector)
    head_expected = _head_schema()

    if not actual.tables:
        # 空库：唯一允许真实建表的路径；残留版本表/未知表/视图/触发器先拒绝。
        remaining = [n for n in inspector.get_table_names() if n != _VERSION_TABLE]
        if remaining:
            raise SchemaMismatchError([f"存在未知表 {sorted(remaining)}"])
        version = (
            _read_version(inspector, _KNOWN_REVISIONS)
            if _VERSION_TABLE in inspector.get_table_names()
            else None
        )
        if version is not None and version.kind != "malformed":
            raise UnsupportedRevisionError(
                f"存在空的版本表但没有任何业务表（{version.kind}）；拒绝自动重建"
            )
        if version is not None:
            raise UnsupportedRevisionError(f"alembic_version 不可识别：{version.detail}")
        if extra:
            raise SchemaMismatchError(extra)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="当前 head 创建后结构仍与期望不一致")
        return MigrationResult(action="created", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    version = _read_version(inspector, _KNOWN_REVISIONS)
    if version.kind == "unknown":
        raise UnsupportedRevisionError(
            f"数据库 revision {version.revision!r} 不是已知 revision {_KNOWN_REVISIONS}；拒绝自动变更"
        )
    if version.kind == "malformed":
        raise UnsupportedRevisionError(f"alembic_version 不可识别：{version.detail}")

    if version.kind == "valid" and version.revision == HEAD_REVISION:
        # 当前 head：必须精确匹配 head 期望才 unchanged；漂移/多余对象零写入拒绝。
        problems = extra + _compare(head_expected, actual) + _check_community_constraints(inspector, HEAD_REVISION)
        if problems:
            raise SchemaMismatchError(problems)
        return MigrationResult(action="unchanged", revision=HEAD_REVISION, tables=len(actual.tables))

    if version.kind == "valid" and version.revision == REV_0014:
        problems = extra + _compare(_rev_0014_schema(), actual) + _check_community_constraints(inspector, REV_0014)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0013:
        problems = extra + _compare(_rev_0013_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0012:
        problems = extra + _compare(_rev_0012_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0011:
        problems = extra + _compare(_rev_0011_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0010:
        problems = extra + _compare(_rev_0010_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0009:
        problems = extra + _compare(_rev_0009_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0008:
        problems = extra + _compare(_rev_0008_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0007:
        problems = extra + _compare(_rev_0007_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0006:
        problems = extra + _compare(_rev_0006_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0005:
        problems = extra + _compare(_rev_0005_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0004:
        # 已知 0004：必须精确匹配 0004 期望才升级；漂移/多余对象零写入拒绝。
        problems = extra + _compare(_rev_0004_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == REV_0003:
        # 已知 0003：必须精确匹配 0003 期望才升级；漂移/多余对象零写入拒绝。
        problems = extra + _compare(_rev_0003_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    if version.kind == "valid" and version.revision == MID_REVISION:
        # 已知 0002：必须精确匹配 0002 期望才升级；漂移/多余对象零写入拒绝。
        problems = extra + _compare(_mid_schema(), actual)
        if problems:
            raise SchemaMismatchError(problems)
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    # 其余（已知 0001 或无版本）：必须精确匹配冻结 0001 才可能 upgrade/adopt。
    if version.kind == "missing":
        # 无版本当前 schema 不当作旧库自动 stamp：结构已等于 head 时明确拒绝。
        if not extra and not _compare(head_expected, actual):
            raise SchemaMismatchError(
                ["无版本库结构已等于当前 head，但缺少版本记录"],
                message="拒绝把无版本当前 schema 自动 stamp 为 head",
            )
    problems = extra + _compare(_frozen_schema(), actual)
    if problems:
        raise SchemaMismatchError(problems)

    if version.kind == "valid":
        # 已知 0001 且结构精确 → 顺序升级 0002、0003、0004、0005。
        _end_read_transaction(connection)
        _run_upgrade_to(connection, HEAD_REVISION)
        rebuilt = _reflect_after_write(connection)
        drift = _compare(head_expected, rebuilt)
        if drift:
            raise SchemaMismatchError(drift, message="升级到当前 head 后结构仍与期望不一致")
        return MigrationResult(action="upgraded", revision=HEAD_REVISION, tables=len(rebuilt.tables))

    # 无版本且精确 0001 → 先严格 adopt（stamp 0001）再 upgrade 到 head。
    _end_read_transaction(connection)
    _run_stamp(connection)
    _run_upgrade_to(connection, HEAD_REVISION)
    rebuilt = _reflect_after_write(connection)
    drift = _compare(head_expected, rebuilt)
    if drift:
        raise SchemaMismatchError(drift, message="认领并升级到当前 head 后结构仍与期望不一致")
    return MigrationResult(action="adopted", revision=HEAD_REVISION, tables=len(rebuilt.tables))
