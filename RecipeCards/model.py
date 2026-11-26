"""数据模型：菜谱、排版设置，以及文本解析和文件读写。"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "菜谱卡片"
APP_ID = "RecipeCards"


# ---------------------------------------------------------------- 菜谱 ----
@dataclass
class Recipe:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: str = ""
    category: str = ""
    servings: str = ""
    prep_time: str = ""
    cook_time: str = ""
    ingredients: str = ""   # 每行一种原料
    prep: str = ""          # 每行一项预处理
    steps: str = ""         # 每行一个步骤
    tips: str = ""          # 小贴士，每行一段
    source: str = ""        # 页脚：来源/备注
    updated: float = 0.0

    @classmethod
    def from_dict(cls, d: dict) -> "Recipe":
        names = {f.name for f in fields(cls)}
        r = cls(**{k: v for k, v in d.items() if k in names})
        if not r.id:
            r.id = uuid.uuid4().hex[:12]
        return r

    def to_dict(self) -> dict:
        return asdict(self)

    def content_key(self) -> str:
        d = self.to_dict()
        d.pop("updated", None)
        return json.dumps(d, ensure_ascii=False, sort_keys=True)

    @property
    def display_title(self) -> str:
        return self.title.strip() or "未命名菜谱"


# ------------------------------------------------------------- 文本解析 ----
_BULLET_RE = re.compile(
    r"^\s*(?:"
    r"[-–—•·*●○◆◇▪■□]\s*"                           # 项目符号
    r"|(?:步骤|第)?\s*\d{1,2}\s*(?:步)?(?:[\.．](?!\d)|[\)、:：）])\s*"  # 1. 1、 1) 第1步：
    r"|[(（]\d{1,2}[)）]\s*"                         # (1)
    r"|[①-⑳]\s*"                                     # ①
    r")"
)


def strip_numbering(line: str) -> str:
    """去掉用户自己写的序号/项目符号（排版时会自动编号）。"""
    out = _BULLET_RE.sub("", line, count=1).strip()
    return out or line.strip()


def parse_lines(text: str, strip_numbers: bool = True) -> list[str]:
    out = []
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        out.append(strip_numbering(s) if strip_numbers else s)
    return out


@dataclass
class Ingredient:
    name: str
    amount: str = ""
    is_group: bool = False   # 分组标题，如【调料】


_AMOUNT_RE = re.compile(
    r"^(?P<name>.*?\S)\s*(?P<amt>(?:约|大约|~|～)?\d[\d.,/～~\-–]*\s?(?:[^\d\s]\S{0,10})?)$")
_KEYWORD_RE = re.compile(r"^(.+?)\s*(适量|少许|若干|少量|一小撮|一撮|一点点|一点|随意|按口味|酌量)$")
_UNITS = ("小勺|大勺|小匙|大匙|汤匙|茶匙|毫升|千克|公斤|个|颗|只|根|片|瓣|勺|匙|克|斤|两|杯|碗|把|块|条|张|粒|枚|段|朵|袋|包|盒|罐|瓶|"
          "kg|g|ml|l|L|tbsp|tsp|cups?|oz|lb")
_AMOUNT_FIRST_RE = re.compile(
    rf"^(?P<amt>(?:约)?\d[\d.,/～~\-–]*\s?(?:{_UNITS}))\s*(?P<name>[^\d\s].*)$")
_GROUP_RE = re.compile(r"^\s*(?:【(.+?)】|\[(.+?)\]|#+\s*(.+?))\s*[:：]?\s*$")


def parse_ingredient_line(line: str) -> Ingredient:
    s = line.strip()
    m = _GROUP_RE.match(s)
    if m:
        return Ingredient(name=next(g for g in m.groups() if g), is_group=True)
    # 以冒号结尾，视为分组：如「腌料：」
    if s[-1:] in (":", "：") and len(s) > 1:
        return Ingredient(name=s[:-1].strip(), is_group=True)
    s = re.sub(r"^[-–—•·*●○]\s*", "", s)
    # 1) 显式分隔符：| ｜ Tab 或连续两个以上空格
    for sep in ("|", "｜", "\t"):
        if sep in s:
            a, b = s.split(sep, 1)
            return Ingredient(a.strip(), b.strip())
    m = re.search(r"\s{2,}|　+", s)
    if m:
        return Ingredient(s[: m.start()].strip(), s[m.end():].strip())
    # 2) 中间的冒号：「盐：适量」
    m = re.match(r"^(.+?)[:：]\s*(.+)$", s)
    if m:
        return Ingredient(m.group(1).strip(), m.group(2).strip())
    # 3) 末尾是“数字+单位”：「五花肉500g」「番茄 2个（约400g）」「Olive oil 2 tbsp」
    m = _AMOUNT_RE.match(s)
    if m:
        return Ingredient(m.group("name").strip(), m.group("amt").strip())
    # 4) 末尾是“适量/少许”等
    m = _KEYWORD_RE.match(s)
    if m:
        return Ingredient(m.group(1).strip(), m.group(2).strip())
    # 5) 用量写在前面：「2个鸡蛋」「1/2小勺 盐」
    m = _AMOUNT_FIRST_RE.match(s)
    if m:
        return Ingredient(m.group("name").strip(), m.group("amt").strip())
    # 6) 最后一个空格
    if " " in s:
        a, b = s.rsplit(" ", 1)
        return Ingredient(a.strip(), b.strip())
    return Ingredient(s, "")


def parse_ingredients(text: str) -> list[Ingredient]:
    return [parse_ingredient_line(l) for l in (text or "").splitlines() if l.strip()]


# ------------------------------------------------------------- 排版设置 ----
# key: (显示名, 宽mm, 高mm)
CARD_PRESETS: dict[str, tuple[str, float, float]] = {
    "landscape": ("横卡 140×99 mm（索引卡比例，每页 4 张）", 140, 99),
    "large": ("大卡 99×140 mm（竖版）", 99, 140),
    "medium": ("中卡 99×93 mm", 99, 93),
    "small": ("小卡 99×70 mm（横版）", 99, 70),
    "us4x6": ("4×6 英寸 152×102 mm（标准菜谱盒）", 152.4, 101.6),
    "us3x5": ("3×5 英寸 127×76 mm（标准菜谱盒）", 127, 76.2),
    "custom": ("自定义尺寸", 0, 0),
}

CUT_MARK_MODES = {
    "both": "角线 + 浅色虚线",
    "corners": "仅角线（页边）",
    "lines": "仅浅色虚线",
    "none": "不画",
}

DUPLEX_MODES = {
    "single": "单面（所有内容在正面）",
    "long": "双面 · 长边翻转（像翻书）",
    "short": "双面 · 短边翻转（像翻日历）",
}


@dataclass
class Settings:
    card_preset: str = "landscape"
    card_w: float = 140.0
    card_h: float = 99.0
    margin: float = 6.0          # 纸张四周留白（打印机不可打印区）
    gap: float = 0.0             # 卡片间距，0 = 相邻卡片共用一条裁切线
    allow_rotate: bool = True    # 允许旋转卡片以多放几张
    padding: float = 5.0         # 卡片内边距
    cut_marks: str = "both"
    duplex: str = "long"
    steps_on_back: bool = True   # 双面时：正面原料/预处理，背面制作流程
    back_offset_x: float = 0.0   # 背面整体偏移（从背面看，向右为正）
    back_offset_y: float = 0.0   # 背面整体偏移（向下为正）
    theme: str = "elegant"
    custom_fonts: bool = False
    title_font: str = ""
    body_font: str = ""
    max_pt: float = 9.5          # 正文最大字号（自动缩小的起点）
    min_pt: float = 6.5          # 正文最小字号（再放不下就续卡）
    show_footer: bool = True
    data_dir: str = ""
    print_ids: list = field(default_factory=list)   # 勾选打印的菜谱

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        names = {f.name: f for f in fields(cls)}
        kw = {}
        for k, v in d.items():
            if k in names:
                kw[k] = v
        s = cls(**kw)
        s.normalize()
        return s

    def to_dict(self) -> dict:
        return asdict(self)

    def normalize(self):
        if self.card_preset in CARD_PRESETS and self.card_preset != "custom":
            _, self.card_w, self.card_h = CARD_PRESETS[self.card_preset]
        self.card_w = max(30.0, min(float(self.card_w), 297.0))
        self.card_h = max(30.0, min(float(self.card_h), 297.0))
        self.padding = max(0.0, min(float(self.padding), min(self.card_w, self.card_h) / 4))
        if not isinstance(self.print_ids, list):
            self.print_ids = []
        self.min_pt = max(4.0, float(self.min_pt))
        self.max_pt = max(self.min_pt, float(self.max_pt))
        if self.cut_marks not in CUT_MARK_MODES:
            self.cut_marks = "both"
        if self.duplex not in DUPLEX_MODES:
            self.duplex = "single"

    def layout_key(self) -> str:
        d = self.to_dict()
        for k in ("data_dir", "print_ids"):
            d.pop(k, None)
        return json.dumps(d, sort_keys=True)

    @property
    def is_duplex(self) -> bool:
        return self.duplex in ("long", "short")


# ------------------------------------------------------------- 文件存储 ----
def resource_path(*parts: str) -> Path:
    """程序自带资源（示例、图标），兼容 PyInstaller 打包。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)


def default_data_dir() -> Path:
    home = Path.home()
    docs = home / "Documents"
    if os.name == "nt":
        try:  # 取真实的“文档”目录（可能被移到 D 盘或 OneDrive）
            import ctypes.wintypes
            buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
            ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf)
            if buf.value:
                docs = Path(buf.value)
        except Exception:
            pass
    if not docs.exists():
        docs = home
    return docs / "菜谱卡片"


def config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / APP_ID / "settings.json"


class Store:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or self.load_settings()
        self.data_dir = Path(self.settings.data_dir) if self.settings.data_dir else default_data_dir()
        try:
            (self.data_dir / "recipes").mkdir(parents=True, exist_ok=True)
        except OSError:  # 自定义文件夹不可用（U 盘拔了等），退回默认位置
            self.data_dir = default_data_dir()
            (self.data_dir / "recipes").mkdir(parents=True, exist_ok=True)
        self.recipe_dir = self.data_dir / "recipes"
        self.export_dir = self.data_dir / "导出"

    # 设置 -------------------------------------------------------------
    @staticmethod
    def load_settings() -> Settings:
        p = config_path()
        try:
            return Settings.from_dict(json.loads(p.read_text("utf-8")))
        except Exception:
            return Settings()

    def save_settings(self):
        p = config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.settings.to_dict(), ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, p)

    # 菜谱 -------------------------------------------------------------
    def _path(self, rid: str) -> Path:
        return self.recipe_dir / f"{rid}.json"

    def load_all(self) -> list[Recipe]:
        out = []
        for p in sorted(self.recipe_dir.glob("*.json")):
            try:
                out.append(Recipe.from_dict(json.loads(p.read_text("utf-8"))))
            except Exception as e:  # 损坏的文件跳过
                print("跳过无法读取的文件", p, e)
        return out

    def save(self, r: Recipe):
        r.updated = time.time()
        p = self._path(r.id)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(r.to_dict(), ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, p)

    def delete(self, r: Recipe):
        p = self._path(r.id)
        if p.exists():
            trash = self.data_dir / "回收站"
            trash.mkdir(exist_ok=True)
            shutil.move(str(p), str(trash / p.name))

    def install_samples_if_empty(self) -> bool:
        if any(self.recipe_dir.glob("*.json")):
            return False
        src = resource_path("samples")
        n = 0
        for p in sorted(src.glob("*.json")):
            shutil.copy(p, self.recipe_dir / p.name)
            n += 1
        return n > 0
