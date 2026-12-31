# -*- coding: utf-8 -*-
"""事实卡 v2：按 packages/<pkg>/fact_fields.json 从正文段落与表格回扫指标值。

- numeric 字段：按字段目标单位用 evidence/numeric_units.py 的系数换算（不再逐字段复制换算表），按精度容差聚类；
- text 字段（项目身份）：原文短语聚类，只作信息卡；
- mentions 字段（水文成果）：多值罗列（重现期/洪峰/洪量/径流深/排涝模数/设计水位），不做冲突裁决；
- --candidates：两遍模型候选入口（{field,loc,quote,value,unit}），可一次给 pass1/pass2 两个 JSON；
  仅当 loc 存在、quote 逐字在原文、value 出现在 quote 中才采纳（source=model_candidate_confirmed）。
  两遍取并集，但同字段/同定位/同值的证据只计一次（含确定性正则已抽到的同一处），避免放大
  mention_count 或多数派；逐条审计写 fact_candidate_log.json（accepted/appended/reason/file/pass）。

用法:
  python scripts/facts/facts.py --extract _run/<slug>/extract --pkg hydro [--out _run/<slug>/facts] [--candidates pass1.json pass2.json]
"""
import argparse
import json
import re
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = SKILL_ROOT / "scripts" / "evidence"
if str(EVIDENCE_DIR) not in sys.path:
    sys.path.insert(0, str(EVIDENCE_DIR))
try:
    from numeric_units import convert as unit_convert
except Exception:  # pragma: no cover
    unit_convert = None


def norm(s):
    return re.sub(r"\s+", "", (s or "").replace("\u3000", ""))


def dec_places(rawnum):
    rawnum = str(rawnum).strip()
    return len(rawnum.split(".")[1]) if "." in rawnum else 0


def same_value(a, b, tol=1e-9):
    """按两者中较粗的小数位判定修约一致。"""
    da, db = dec_places(a[0]), dec_places(b[0])
    dp = min(da, db)
    return abs(float(a[1]) - float(b[1])) <= 0.5 * (10 ** (-dp)) + tol


def cluster_mentions(mentions):
    """mentions: list of dict with 'rawnum','nvalue'. Returns clusters list."""
    items = []
    for m in mentions:
        items.append((str(m["rawnum"]), float(m["nvalue"]), m))
    items.sort(key=lambda t: (t[1], -dec_places(t[0])))
    clusters = []
    for raw, v, m in items:
        placed = False
        for c in clusters:
            if same_value((c["rep_raw"], c["rep_value"]), (raw, v)):
                c["mentions"].append(m)
                placed = True
                break
        if not placed:
            clusters.append({"rep_raw": raw, "rep_value": v, "mentions": [m]})
    return clusters


def pick_table_cols(table, hint):
    caption = table.get("caption") or ""
    if hint not in norm(caption):
        return None
    return caption


# ---- 对象归属（object_bind，2026-12-24 重写）：先判断取值属于谁，再比较数值。
# 多水库报告里各水库的特征值要归到各自水库。旧规则按整段判断——段里先点名的是 {area} 就整段归它，
# {area} 不在正文出现就干脆不筛——漏在三处：
#   ① 一段话写几座水库（“甲水库正常蓄水位100m，乙水库正常蓄水位105m”）时整段归了甲，乙的值成了甲的“冲突”；
#   ② 对象名只在名字前不是汉字时才认得出，“其中枫林水库…”认不出来，别家水库的值被当成本对象的；
#   ③ --area 没命中（拼错、或只出现在表头）时放宽过滤，多水库报告的取值全部池进同一张卡。
# 现在逐个取值判归属：分句点名（与取值同一分句里最近的对象）→ 同句点名 → 段落点名（整段只点名一个对象）
# → 章节路径（只作补充）；表格优先看表头列，其次行名。判断不了的列为待核实：保留原文、不参与冲突判定与
# 数字修订，也不会静默丢弃（facts/fact_attribution.json）。
_OBJ_TOKEN_RE = re.compile(r"(?<![\u4e00-\u9fa5])([\u4e00-\u9fa5]{2,3})(?:水库|水电站|电站|大坝)")   # 名字前不是汉字：段首、标点后
_OBJ_HIT_RE = re.compile(r"([\u4e00-\u9fa5]{1,4}?)(?:水库|水电站|电站|大坝)")                      # 句中也认（名字前可粘着别的字）
_OBJ_SUFFIX_RE = re.compile(r"(?:水库工程|水库|水电站|电站|大坝|枢纽)$")
_OBJ_GENERIC_RE = re.compile(
    r"老旧|病险|中小型|小型|中型|大型|梯级|水库|水电站|电站|大坝|枢纽|部分|全部|各个|所有|各类|"
    r"非线性|线性|已建|拟建|规划|在建|新建|扩建|土坝|土石坝|混凝土|均质|心墙|河川|山谷|平原|"
    r"年调节|季调节|日调节|径流|抽水蓄能|蓄能|水力|处老|现有|现状|原有|历史|典型|上述|"
    r"相关|主要|重要|一般|其他|另外|以上|以下|控制|附近|周边|下游|上游|干流|支流|流域|渠道|坝后|"
    r"调节|保障|利用|联合|承接|收集|施工|分析|评估|提高|全面|根据|由于|考虑|情况|时候|以及|"
    r"一旦|加强|包括|参数|落实|结合|开展|增设|目前|保证|承担|确保|距离|满足|完善|守牢|进行|"
    r"采取|要求|涉及|位于|存在|达到|超过|低于|高于|属于|成为|作为|具有|设有|建有|均为|共计|合计|"
    r"一是|二是|三是|四是|五是|六是|七是|八是|九是|十是|水情|工情|雨情|险情|汛情|灾情|该|此|这|两|各|每|全|某|本|其|座")
# 名字前粘着的虚词 / 时间词：去掉它们剩下的才是主体名（“其中枫林水库”→枫林，“9月七星水库”→七星）
_LEAD_OK = set("其中之与和或及的在对于从向至到为是按将把使由被经自而过并且而均已同也都既又则而即如例见月年日时分底初末")
# 这些修饰语区分的是不同的对象：“新七星水库”不是“七星水库”
_OBJ_MODIFIERS = re.compile(r"^[新老上下大小东西南北前后里外主副重改扩一二三四五六七八九十]+$")
# 对象名后面紧跟这些词，说明它正被当作一个对象提到（“枫林水库位于…”“军潭水库的…”）；
# 动词短语后面跟的是别的（“通过水库调蓄”“直至水库水位”）
_OBJ_PREDICATE = re.compile(
    r"^(?:位于|坐落于?在?|座落于?在?|地处|距|为一座|是一座|工程|将|为|是|的|总库容|正常蓄水位|死水位|汛限水位|"
    r"设计洪水位|校核洪水位|坝址|溢洪道|集雨面积|控制流域面积|最大坝高|坝顶高程)")
_OBJ_TAIL_STOP = set("为是的地得了在于和与及或至到对从向按将被由使让经把因故而则即均已也都就还又")
# 介绍性谓语：对象正在被当作一个对象介绍（“枫林水库位于…”“共产主义水库工程…”），后面跟指标名的不算这么强
_OBJ_STRONG_PRED = re.compile(r"^(?:位于|坐落于?在?|座落于?在?|地处|距|为一座|是一座|工程)")
# 分号算并列句的边界：分号后通常另起主语（“…枫林水库…，总库容1088万m3；青龙水库…，总库容1200万m3”）
_SENT_END = "。！？!?；\n"
_CLAUSE_SEP = "，,：:"
_COORDINATION = re.compile(r"(?:分别|各为|均为|同为|依次)")
_ESTABLISH_COUNT = 6      # 全文出现这么多次以上的主体名也当作成立的对象
# 单字对象名（甲水库、乙水库）在表格里被点名的条件：那一格本身就是对象名（“甲水库”“甲水库（现状）”）
_SINGLE_NAME_CELL = re.compile(r"[\d\s.、（）()]*[\u4e00-\u9fa5]{0,4}水库(?:工程)?(?:[（(].*)?")
_NUM_CELL = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*((?=[A-Za-z万千百亩²³⁰¹⁴⁵⁶⁷⁸⁹‰%℃°])[^\s]*)?\s*$")
# 表头只是“数值 / 指标”这类泛称时，行名点了对象就按行名归属；表头是“除险加固设计”这类工况时，口径不明，转待核实
_GENERIC_HEADER = {"", "数值", "值", "指标", "数量", "取值", "结果", "特征值", "特征参数", "参数", "单位", "项目"}
# 取值前紧挨着水文站 / 雨量站 / 水位站，或所在句的主语是站、指标又是集水面积
# （“芦溪水文站位于…，控制流域面积331km2”“茅洲站（控制流域面积3110km2）”）：是站点的集水面积
_STATION_TAIL = re.compile(r"(?:水文站|雨量站|水位站|测站|[^泵]站)$")
_STATION_NAME = re.compile(r"[\u4e00-\u9fa5]{2,8}(?:水文站|雨量站|水位站)")
_CATCHMENT_KW = re.compile(r"^(?:[^，。；]{0,8}(?:集雨面积|集水面积|流域面积))")
# 非水库类独立水利设施（航运枢纽、拦河坝、电排站、泵站等）：在多对象报告中不带“水库/电站”后缀，
# 若不识别为他对象，它们的库容/水位/集雨面积会落入“未点名”而被塞进主水库名下（2026大纲实测 8/8 假冲突）
_OTHER_FACILITY_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,10})(?:航运枢纽|水利枢纽|拦河坝|拦水坝|滚水坝|溢流坝|电排站|排涝站|泵站)"
)
_CATCHMENT_OTHER_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,8})(?:水流域|河流域|港流域|江流域|模型|涝区|河口断面|断面)"
)
# 区域汇总口径（“已建水库249座…总库容3.76亿m³”）：是多座水库合计，非单座水库参数
_REGIONAL_AGG_RE = re.compile(
    r"(?:已建|现有|现状|全县|全市|全区|流域内|共有|共计|建有)[^，。；]{0,6}(?:水库|水电站|电站)\s*\d+\s*座|"
    r"\d+\s*座(?:大|中|小|各类)?[^，。；]{0,6}(?:水库|水电站|电站)"
)
# 同一水库的不同分建筑物（主坝/副坝/一二溢洪道）：各分建筑物的高程/坝高属于不同实体，不构成同口径冲突
_SUB_DAM_RE = re.compile(r"(主坝|[ⅠⅡⅢⅣⅤ1-5一二三四五号]{1,2}副坝|副坝|第[一二三1-3]溢洪道|左岸溢洪道|右岸溢洪道)")
_SUB_DAM_FIELDS = {"坝顶高程", "最大坝高", "坝顶长度", "溢洪道堰顶高程"}


def _obj_base(name):
    return _OBJ_SUFFIX_RE.sub("", norm(str(name or "")))


def _same_object(a, b):
    """两个写法是否同指一个对象：主体名相等，或一方包含另一方、较短的一方至少两个字，
    且多出的不是“新/老/上/下…”这类修饰语（单字名不按包含算：甲水库不是甲水厍）。"""
    x, y = _obj_base(a), _obj_base(b)
    if not x or not y:
        return False
    if x == y:
        return True
    if (x in y or y in x) and min(len(x), len(y)) >= 2:
        diff = y.replace(x, "") if x in y else x.replace(y, "")
        return not _OBJ_MODIFIERS.match(diff)
    return False


def _base_variants(base):
    """主体名的候选：从长到短依次去掉名字前粘着的字，至少留 2 个字（单字名只在特判时用）。"""
    return [base[i:] for i in range(len(base) - 1)]


def _canonical_base(raw):
    """去掉名字前粘着的虚词 / 时间词后的主体名：取能去掉的前缀都去掉后的最短写法。
    “其中枫林”→枫林、“月七星”→七星；去不掉的留着（“新七星”是新七星水库，不是七星水库）。"""
    for v in reversed(_base_variants(raw)):
        lead = raw[:len(raw) - len(v)]
        if not lead or all(c in _LEAD_OK for c in lead):
            return v
    return raw


def _object_bases(doc, area=""):
    """报告里“成立”的对象：{主体名: 被点名时的写法}。
    在段首、标题、表题、表头或表格首列被点过名，或全文出现 >= _ESTABLISH_COUNT 次。
    句中的动词短语（“通过水库”“直至水库”）两条都够不上，不当对象；单字名（甲水库、乙水库）只在标题、
    表题、表头这类位置被点名、或与 --area 同指时才算——段首的“最大坝高…”“溢洪道是水库…”不算。"""
    counts, named, shown = {}, {}, {}
    area_base = _obj_base(area)

    def add(base, token, naming):
        base = _obj_base(base)
        if not base or (len(base) < 2 and not (naming or (area_base and _same_object(base, area_base)))):
            return
        if _OBJ_GENERIC_RE.search(base):
            return
        counts[base] = counts.get(base, 0) + 1
        shown.setdefault(base, token)
        if naming and (base not in named or len(str(token)) < len(str(named[base]))):
            named[base] = token          # 显示名取被正式点名时最短的写法（“溪山水库”，不是“过对溪山水库”）

    for p in doc.get("paragraphs", []) or []:
        text = p.get("text") or ""
        heading = p.get("kind") == "heading"
        for m in _OBJ_TOKEN_RE.finditer(text):
            add(m.group(1), m.group(0),
                heading or re.fullmatch(r"[\s\d（）()一二三四五六七八九十、.）]*", text[:m.start()]) is not None)
        for m in _OBJ_HIT_RE.finditer(text):
            base = _canonical_base(m.group(1))
            if heading and len(base) == 1 and m.group(0).endswith("水库"):
                add(base, m.group(0), True)
            elif base not in named and not any(v in named for v in _base_variants(m.group(1))):
                add(base, m.group(0), False)
    for p in doc.get("paragraphs", []) or []:
        for m in _OBJ_TOKEN_RE.finditer(str(p.get("section") or "")):      # 章节路径 = 标题，点名位置
            add(m.group(1), m.group(0), True)
    for t in doc.get("tables", []) or []:
        for m in _OBJ_TOKEN_RE.finditer(str(t.get("caption") or "")):
            add(m.group(1), m.group(0), True)
        for ri, row in enumerate(t.get("grid") or []):
            for ci, cell in enumerate(row or []):
                for m in _OBJ_TOKEN_RE.finditer(str(cell or "")):
                    add(m.group(1), m.group(0), ri < 2 or ci == 0)
                if ri < 2 or ci == 0:
                    # 单字名要求这一格本身就是对象名（“甲水库”“甲水库（现状）”）；“最大坝高”这类不算
                    single_ok = _SINGLE_NAME_CELL.match(norm(str(cell or ""))) is not None
                    for m in _OBJ_HIT_RE.finditer(str(cell or "")):
                        base = _canonical_base(m.group(1))
                        if len(_obj_base(base)) > 1 or single_ok:
                            add(base, m.group(0), True)
    return ({b: named.get(b) or shown[b] for b in counts if b in named or counts[b] >= _ESTABLISH_COUNT}, counts)


def _area_in_doc(doc, area):
    """--area 在报告里出现没有：正文、表题、表头行、表格首列都算（只在表头出现也算命中）。"""
    if not area:
        return False
    if any(area in (p.get("text") or "") or area in str(p.get("section") or "")
           for p in doc.get("paragraphs", []) or []):
        return True
    for t in doc.get("tables", []) or []:
        if area in str(t.get("caption") or ""):
            return True
        for ri, row in enumerate(t.get("grid") or []):
            for ci, cell in enumerate(row or []):
                if (ri < 2 or ci == 0) and area in str(cell or ""):
                    return True
    return False


def _condition(text, pos, limit=16):
    """取值前的限定语（工况 / 阶段 / 上下游等），只作提示：“下游十年一遇设计洪水位28.16m”→“下游十年一遇”。"""
    lo = max([text.rfind(ch, 0, pos) for ch in _CLAUSE_SEP + _SENT_END] + [-1]) + 1
    return re.sub(r"\s+", "", text[lo:pos])[-limit:]


class Attributor:
    """逐个取值判断它属于哪个对象。
    keep = 属于 --area（或单对象报告里唯一的那个对象）；drop = 属于别的对象；pending = 判断不了、转待核实。"""

    def __init__(self, doc, area):
        self.area = str(area or "")
        self.area_base = _obj_base(self.area)
        self.targets = [self.area_base] if self.area_base else []      # 算作“本对象”的主体名
        self.established, self.counts = _object_bases(doc, self.area)
        # 通读一遍：--area 有没有以别的后缀出现；正文里还以“X水库位于…/X水库总库容…”提到了哪些对象
        # （没在段首、标题被点过名的也算——判“是不是多对象报告”和列出候选对象都要用）
        self.tokens = dict(self.established)
        seen, strong = {}, set()
        hit = _area_in_doc(doc, self.area)
        for p in doc.get("paragraphs", []) or []:
            text = p.get("text") or ""
            for m in _OBJ_HIT_RE.finditer(text):
                kind, base = self._classify(m.group(1), text[m.end():m.end() + 6])
                if kind == "area":
                    hit = True
                elif kind == "other":
                    seen[base] = seen.get(base, 0) + 1
                    if _OBJ_STRONG_PRED.match(text[m.end():m.end() + 6]):
                        strong.add(base)
                    tok = self.tokens.get(base)
                    if tok is None or len(m.group(0)) < len(tok):
                        self.tokens[base] = m.group(0)
        self.literal_hit = _area_in_doc(doc, self.area)                 # --area 在报告里逐字出现
        self.area_hit = hit
        for b, n in seen.items():
            self.counts[b] = max(self.counts.get(b, 0), n)
        # 候选对象 = 被正式点过名的 + 句中以“X水库位于…/X水库工程…”介绍过的 + 提到两次以上的；
        # 只被指标名带过一次、又没被点名的多半是动词短语（“反映整个大坝”），不算
        known = set(self.established) | strong | {b for b, n in seen.items() if n >= 2}
        others = [b for b in sorted(known)
                  if not any(self._same(b, t) for t in self.targets)]
        # --area 没命中：报告里只有一个对象，或一个对象占绝对多数（溪山报告 76 处是溪山水库、2 处提到庆丰水库），
        # 按这个主要对象归属，别的对象的取值照常排除；有两个以上对象又分不出主次时，各取值属于谁说不清，
        # 全部转待核实，不池进同一张卡
        ranked = sorted(others, key=lambda b: (-self.counts.get(b, 0), b))
        top_n = self.counts.get(ranked[0], 0) if ranked else 0
        second_n = self.counts.get(ranked[1], 0) if len(ranked) > 1 else 0
        dominant = bool(ranked) and top_n >= 5 and top_n * 5 >= 4 * sum(self.counts.get(b, 0) for b in others) \
            and top_n >= 5 * second_n
        self.single = (not hit) and (len(others) == 1 or dominant)
        self.unbound = (not hit) and len(others) >= 2 and not dominant
        self.single_object = self.tokens.get(ranked[0], ranked[0]) if (self.single and ranked) else ""
        self.dominant_counts = [(self.tokens.get(b, b), self.counts.get(b, 0)) for b in ranked] if self.single else []
        if self.single and ranked:
            self.targets.append(ranked[0])
        self.other_objects = [self.tokens.get(b, b) for b in others]
        # 记在取值上的对象名用报告里实际的写法：单对象报告是那个对象的写法，对象名没逐字出现时是主体名对上的写法
        if self.single:
            self.name = self.single_object
        elif not self.literal_hit:
            self.name = next((self.tokens[k] for k in sorted(self.tokens) if self._same(k, self.area_base)), self.area)
        else:
            self.name = self.area
        self.basis, self.pending, self.n_drop = {}, [], 0
        # 表格扫描的门槛用：全部对象绑定数值字段的别名（由 extract_mentions 按规格填）
        self.scan_fields = []
        # 同级并列章节识别：若本对象拥有以对象名命名的独立子章节（如 “编制区域概况 / 柘林水库”），记下父路径前缀，
        # 便于把同父路径下其他并列对象子章节（如 “编制区域概况 / 北岸水”）里未点名的数值排除出去
        self.area_parent_prefixes = set()
        if self.area_base:
            for p in doc.get("paragraphs", []) or []:
                comps = [c.strip() for c in str(p.get("section") or "").split("/") if c.strip()]
                for idx, comp in enumerate(comps):
                    if idx > 0 and self.area_base in comp and len(comp) <= len(self.area) + 6:
                        self.area_parent_prefixes.add("/".join(comps[:idx]))

    def _same(self, a, b):
        return bool(a) and bool(b) and _same_object(a, b)

    def _classify(self, raw, followed):
        """一处像对象名的写法 → (kind, 主体名)：area / other / unknown；是泛指的返回 (None, None)。
        先去掉名字前粘着的字再判泛指：“其中枫林水库”的主体名是枫林，不能因为前面有个“其”字就当泛指丢掉。"""
        raw = raw or ""
        canon = _canonical_base(raw)
        if _OBJ_GENERIC_RE.search(canon):
            return None, None
        if len(canon) < 2 and _OBJ_MODIFIERS.match(canon):      # 单字的“老水库”“新水库”“上水库…”是泛指
            return None, None
        if len(canon) < 2 and canon not in self.established \
                and not any(self._same(canon, t) for t in self.targets) \
                and not (_OBJ_PREDICATE.match(followed or "") and canon[-1] not in _OBJ_TAIL_STOP):
            return None, None
        cands = _base_variants(raw)
        lead = raw[:len(raw) - len(canon)]
        # 前面粘着的是动词短语（“推求溪山水库”“反映整个大坝”）：各档主体名都拿来对已成立的对象；
        # 粘着的是“新/老/上/下”这类修饰语（“新七星水库”）：不往短了剥，它是另一个对象
        cands = cands if (lead and not _OBJ_MODIFIERS.fullmatch(lead)) else \
            (cands[:cands.index(canon) + 1] if canon in cands else [canon])
        for v in cands:                                   # 已成立的对象按最长的主体名对（新七星 ≠ 七星）
            if v in self.established and not _OBJ_GENERIC_RE.search(v):
                return ("area" if any(self._same(v, t) for t in self.targets) else "other"), v
        if any(self._same(canon, t) for t in self.targets):     # 名字前只粘着虚词 / 时间词，且与本对象同指
            return "area", canon
        if canon[-1] not in _OBJ_TAIL_STOP and _OBJ_PREDICATE.match(followed or ""):
            return "other", canon
        return "unknown", canon

    def hits(self, text):
        """这段文字里每一处被认出的对象：(起点, 终点, area/other, 主体名)。认不出、像泛指的都不算。"""
        text = text or ""
        out = []
        for m in _OBJ_HIT_RE.finditer(text):
            kind, base = self._classify(m.group(1), text[m.end():m.end() + 6])
            if kind in ("area", "other"):
                out.append((m.start(), m.end(), kind, base))
        for word in (self.area, self.single_object):      # “骆驼湾水闸”“乐平水利枢纽”这类不带水库/电站后缀的对象名
            if word and len(word) >= 2:
                for m in re.finditer(re.escape(word), text):
                    if not any(h[0] <= m.start() < h[1] for h in out):
                        out.append((m.start(), m.end(), "area", _obj_base(word)))
        return sorted(out)

    def _verdict(self, kind, base, basis):
        if kind == "area":
            return "keep", self.name, basis, ""
        return "drop", (self.tokens.get(base) or base), basis, ""

    def default(self):
        """段落、章节都没有点名时的去处。"""
        if self.single:
            return "keep", self.name, "单对象报告", ""
        return "keep", self.name, "未点名", ""

    def attribute(self, text, pos):
        """pos 处（指标关键词起点）的取值属于谁。返回 (keep/drop/pending, 对象, 依据, 原因)；
        段落里没有任何对象证据时返回 None，交给章节路径。"""
        if self.unbound:
            return ("pending", "", "", "对象未命中：--area 不在报告里，报告里又有多个对象，这条取值属于谁说不清")
        hits = self.hits(text)
        sent_lo = max([text.rfind(ch, 0, pos) for ch in _SENT_END] + [-1]) + 1
        if _CATCHMENT_KW.match(text[pos:pos + 14]):
            station_near = _STATION_TAIL.search(re.sub(r"[（(]\s*$", "", text[max(0, pos - 14):pos]))
            station_subject = (_STATION_NAME.search(text[sent_lo:pos])
                               and not [h for h in hits if sent_lo <= h[0] < pos])
            if station_near or station_subject:
                return ("drop", "水文站", "站点集水面积", "")
        # 区域多座水库汇总（如“已建水库249座…总库容3.76亿m³”）：不是单座主水库的取值
        if not [h for h in hits if sent_lo <= h[0] < pos and h[2] == "area"] and _REGIONAL_AGG_RE.search(text[sent_lo:pos]):
            return ("drop", "区域水库汇总", "区域汇总口径", "")
        before = [h for h in hits if sent_lo <= h[0] < pos]
        clause_lo = max([text.rfind(ch, 0, pos) for ch in _CLAUSE_SEP] + [sent_lo - 1]) + 1
        in_clause = [h for h in before if h[0] >= clause_lo]
        # 非水库设施（航运枢纽/拦河坝/电排站/泵站等）：同分句、同句或同段前文点名了该设施且未点名本对象时，归入他对象排除
        fac_hits = [m for m in _OTHER_FACILITY_RE.finditer(text, sent_lo, pos)
                    if not (self.area_base and self.area_base in m.group(0))]
        fac_in_clause = [m for m in fac_hits if m.start() >= clause_lo]
        if fac_in_clause and not any(h[2] == "area" for h in in_clause):
            return ("drop", fac_in_clause[-1].group(0), "非水库工程点名", "")
        if not before and fac_hits:
            return ("drop", fac_hits[-1].group(0), "非水库工程点名", "")
        if not hits:
            fac_para = [m for m in _OTHER_FACILITY_RE.finditer(text, 0, pos)
                        if not (self.area_base and self.area_base in m.group(0))]
            if fac_para:
                return ("drop", fac_para[-1].group(0), "非水库工程点名", "")
        # 多对象报告里，未点名水库却点名了独立河流流域/模型/断面/涝区的集水面积，不应塞进主水库
        if not before and len(self.other_objects) >= 2 and _CATCHMENT_KW.match(text[pos:pos + 14]):
            cm = list(_CATCHMENT_OTHER_RE.finditer(text, sent_lo, pos))
            if cm and not any(self.area_base and self.area_base in m.group(0) for m in cm):
                return ("drop", cm[-1].group(0), "流域/模型集水面积", "")
        cand = in_clause or before
        _key_of = lambda h: (h[2], self.area_base if h[2] == "area" else h[3])   # noqa: E731
        if cand:
            distinct = list(dict.fromkeys(_key_of(h) for h in cand))
            ours = any(k == "area" for k, _ in distinct)
            if len(distinct) >= 2 and ours and (in_clause or _COORDINATION.search(text[clause_lo:pos])):
                return ("pending", "", "", "多对象并列：同一分句里同时提到本对象和别的对象，取值属于谁说不清")
            if not in_clause and len(distinct) >= 2:
                # 同句不同分句：前面点了多个对象，这一分句又没点名（“…七星水库…，铁路坪水文站控制流域面积311km2”）
                if ours:
                    return ("pending", "", "", "多对象同句：这一分句没点名，前面的分句提到了本对象和别的对象，取值属于谁说不清")
                return self._verdict(*distinct[-1], "同句点名")
            return self._verdict(*distinct[-1], "分句点名" if in_clause else "同句点名")
        # 这一句没点名：同段前面的句子只点名过一个对象时沿用（“军潭水库为年调节水库。坝址以上控制流域面积350km2”）
        earlier = list(dict.fromkeys(_key_of(h) for h in hits if h[0] < sent_lo))
        if len(earlier) == 1:
            return self._verdict(*earlier[0], "段落点名")
        para = list(dict.fromkeys(_key_of(h) for h in hits))
        if para:
            if len(para) == 1:
                return self._verdict(*para[0], "段落点名")
            if any(k == "area" for k, _ in para):
                return ("pending", "", "", "多对象同段：这一句没点名，整段却提到多个对象，取值属于谁说不清")
            return self._verdict(*para[-1], "段落点名")        # 整段都是别的对象
        return None

    def section_object(self, section):
        """章节路径里点名的对象（取最深的一级）；没有返回 None。"""
        for comp in reversed(str(section or "").split("/")):
            hs = self.hits(comp)
            if hs:
                return hs[-1]
        return None

    def by_section(self, section):
        so = self.section_object(section)
        if so:
            return self._verdict(so[2], so[3], "章节路径")
        if self.area_parent_prefixes and section:
            comps = [c.strip() for c in str(section).split("/") if c.strip()]
            for idx in range(1, len(comps)):
                if "/".join(comps[:idx]) in self.area_parent_prefixes and self.area_base not in comps[idx]:
                    return ("drop", comps[idx], "同级他对象章节", "")
        return self.default()

    def note(self, verdict, obj, basis):
        if verdict == "keep":
            self.basis[basis] = self.basis.get(basis, 0) + 1
        elif verdict == "drop":
            self.n_drop += 1

    def add_pending(self, key, m, reason):
        self.pending.append({"field": key, "loc": m.get("loc"), "raw": m.get("raw"), "value": m.get("value"),
                             "unit": m.get("unit"), "condition": m.get("condition", ""),
                             "text": (m.pop("_text", "") or "")[:200], "reason": reason})

    def header_object(self, header):
        """表头一格是不是对象名。"""
        hs = self.hits(header)
        return (hs[0][2], hs[0][3]) if hs else None

    def table_mentions(self, doc, f, key):
        """水库字段的表格取值。只有两种表会处理：
        ① 表头就是对象名（“项目 | 甲水库 | 乙水库”）——按列归属：本对象列计入，别家列排除，没有对象名的列转待核实；
        ② 行名是指标、表头却是工况 / 阶段（工程特性表的“除险加固设计 | 本次改造后”）——列不是对象，没法比，转待核实，
           不自动计入也不静默丢弃。其余表（站网一览、调洪成果等）不碰。"""
        out, al = [], [norm(a) for a in (f.get("aliases") or []) + [key] if a]

        def strip_no(label):
            return re.sub(r"^[\d一二三四五六七八九十（）().、\s]+", "", norm(label))

        def is_alias(lab, aliases):
            """行名是不是某个字段：去掉编号后等于别名，或别名后面紧跟括号 / 冒号 / 单位
            （“3.正常蓄水位”“设计洪水位（P=1%）”算；“正常蓄水位以下库容”“设计洪水位时最大下泄流量”是别的量）。"""
            return label_field(lab, aliases) is not None

        def label_field(label, aliases):
            """行名对应的别名；行名是“对象名 + 指标”（“黄龙水库正常蓄水位”）时也认，并带出那个对象。"""
            lab = strip_no(label)
            hit = next((a for a in aliases if a and (lab == a or (lab.startswith(a) and lab[len(a)] in "（(：:〔【m％%‰"))), "")
            if hit:
                return hit, None
            hs = self.hits(lab)
            if hs and hs[0][0] == 0:
                rest = lab[hs[0][1]:]
                hit = next((a for a in aliases if a and rest.startswith(a)), "")
                if hit:
                    return hit, hs[0]
            return None

        target = f.get("unit", "")
        for t in doc.get("tables", []) or []:
            grid = [list(r or []) for r in (t.get("grid") or [])]
            if len(grid) < 2:
                continue
            ncol = max(len(r) for r in grid)
            cell = lambda r, c: str(grid[r][c]).strip() if c < len(grid[r]) and grid[r][c] not in (None, "") else ""   # noqa: E731
            # 表头行：前三行里第一行有两个以上非空格的（特性表首行常是只有一格的表名）
            hr = next((ri for ri in range(min(3, len(grid))) if sum(1 for c in range(ncol) if cell(ri, c)) >= 2), 0)
            headers = [norm(cell(hr, c)) for c in range(ncol)]
            cols = {c: self.header_object(headers[c]) for c in range(1, ncol)}
            cols = {c: v for c, v in cols.items() if v}
            rows = [(ri, cell(ri, 0)) for ri in range(hr + 1, len(grid)) if cell(ri, 0)]
            mine = [(ri, lab, lf) for ri, lab in rows for lf in (label_field(lab, al),) if lf]
            if not cols:
                # 没有对象名的表头：只在“行名是多个水库字段”的特性表里列待核实，别的表不碰
                # （门槛按全部对象绑定字段数：本字段自己的别名只有一个，数不出两个）
                fields_here = {k for k, als in self.scan_fields for _, lab in rows if is_alias(lab, als)}
                side_by_side = any(sum(1 for c in range(1, ncol) if _NUM_CELL.match(cell(ri, c))) >= 2
                                   for ri, _, _ in mine)
                row_named = any(lf[1] is not None for _, _, lf in mine)       # 行名点了对象：归属有据，照常处理
                if not mine or (len(fields_here) < 2 and not side_by_side and not row_named):
                    continue
            for ri, lab, (_, lab_obj) in mine:
                for c in range(1, ncol):
                    raw = cell(ri, c)
                    mt = _NUM_CELL.match(raw)
                    if not mt:
                        continue
                    num, u = float(mt.group(1)), (mt.group(2) or target)
                    try:
                        nv = unit_convert(num, u, target) if unit_convert else (num if u == target else None)
                    except Exception:
                        continue
                    if nv is None:
                        continue
                    m = {"loc": t.get("tid"), "raw": raw, "rawnum": mt.group(1), "unit": u, "nvalue": round(nv, 8),
                         "value": num, "mode": "numeric", "source": "table", "row": ri, "col": c,
                         "rowlabel": lab, "colheader": headers[c], "caption": t.get("caption") or "",
                         "condition": headers[c], "_text": f"{t.get('caption') or ''} / {lab} / {headers[c]} = {raw}"}
                    if not cols:
                        if lab_obj and norm(headers[c]) in _GENERIC_HEADER:
                            # 表头只是“数值 / 指标”，行名点了对象：按行名归属
                            kind, base = lab_obj[2], lab_obj[3]
                            m["object"], m["object_basis"] = self.token(kind, base), "行名"
                            verdict = "keep" if kind == "area" else "drop"
                            self.note(verdict, m["object"], "行名")
                            if verdict == "keep":
                                m.pop("condition", None)
                                out.append(m)
                            continue
                        why = (f"表格列为工况：表头“{headers[c]}”不是对象名，取值所在列的口径不明，未参与比对"
                               if norm(headers[c]) not in _GENERIC_HEADER else
                               f"表格归属不明：表头“{headers[c] or '（空）'}”与行名都没有对象名，取值属于谁说不清，未参与比对")
                        self.add_pending(key, m, why)
                        continue
                    kind, base = cols[c]
                    if lab_obj and (lab_obj[2], lab_obj[3]) != (kind, base):
                        m["object"], m["object_basis"] = "", ""
                        self.add_pending(key, m, f"证据矛盾：表头点名“{self.token(kind, base)}”，行名却点名“{self.token(*lab_obj[2:])}”")
                        continue
                    m["object"], m["object_basis"] = self.token(kind, base), "表头列"
                    verdict = "keep" if kind == "area" else "drop"
                    self.note(verdict, m["object"], "表头列")
                    if verdict == "keep":
                        out.append(m)
        return out

    def token(self, kind, base):
        return self.name if kind == "area" else (self.tokens.get(base) or base)

    def notice(self):
        if self.unbound:
            return (f"指定对象“{self.area}”没有在报告里出现（请核对拼写），报告里识别到 {len(self.other_objects)} 个对象："
                    f"{'、'.join(self.other_objects)}。为避免把不同对象的取值混在一起比较，对象绑定字段的取值全部转待核实；"
                    f"请用 --area 指定要审的对象后重跑。")
        if self.single:
            ranked = "、".join(f"“{t}”（{n} 处）" for t, n in self.dominant_counts[:4])
            return (f"指定对象“{self.area}”没有在报告里出现；报告的主要对象是{ranked}，按"
                    f"“{self.single_object}”归属，其他对象的取值已排除。建议用 --area {self.single_object} 重跑。")
        if not self.literal_hit:
            # 命中只是按主体名对上的（“青龙水厍”对上“青龙水库”）：归属照常做，但要把名字没逐字出现说出来
            return (f"指定对象“{self.area}”没有在报告里逐字出现（请核对对象名，尤其是后缀）；"
                    f"按主体名对应到“{self.name}”归属。")
        return ""

    def report(self):
        return {"schema": "dr-dr/fact-attribution@1", "area": self.area, "area_hit": self.area_hit,
                "literal_hit": self.literal_hit,
                "mode": "unbound" if self.unbound else ("single_object" if self.single else "bound"),
                "objects": [self.established[b] for b in sorted(self.established)],
                "other_objects": self.other_objects,
                "basis_counts": dict(sorted(self.basis.items())),
                "excluded_other_object": self.n_drop,
                "pending": self.pending,
                "affected_fields": sorted({x["field"] for x in self.pending}),
                "notice": self.notice()}


def _numeric_or_none(text):
    try:
        return float(str(text).replace(",", ""))
    except Exception:
        return None


# 约数限定：取值是“近60万亩”“约105.3km2”这类概括说法。约数只当证据，不作为改数依据
# （瓦埠湖：“耕地面积近60万亩”与“保护耕地57万亩”并不矛盾，不能据多数派把 57 改成 60）。
APPROX_WORDS = {"近", "约", "约为", "约有", "约达", "大约", "共约", "近约"}


def load_spec(pkg="hydro"):
    """读取 fact_fields.json；pkg 可为逗号分隔的多个包，字段按顺序合并成一份规格。"""
    pkgs = [x.strip() for x in str(pkg).split(",") if x.strip()] or ["hydro"]
    specs = []
    for name in pkgs:
        p = SKILL_ROOT / "packages" / name / "fact_fields.json"
        if p.exists():
            specs.append(json.loads(p.read_text(encoding="utf-8")))
    if not specs:
        return None
    merged = dict(specs[0])
    merged["fields"] = [f for s in specs for f in s["fields"]]
    merged["package"] = ",".join(pkgs)
    # 表格扫描这类包级开关：任一包打开就打开（默认只带第一个包的顶层键，水库包的开关不能丢）
    merged["object_table_scan"] = any(bool(s.get("object_table_scan")) for s in specs)
    return merged


def extract_mentions(doc, spec):
    fields = spec["fields"]
    # 事实卡绑定具名对象：scope_include 里的 {area} 由运行时的 --area 给出（默认“两湖”，即安徽样例）。
    # 不能用“涝区”这类泛词代替——安徽实测会把各排片、各水位带的耕地都抽进同一张卡，真信号被淹没。
    area = str(spec.get("_area") or "两湖")
    # object_bind 字段：逐个取值先判它属于哪个对象，再进事实卡（没有这类字段的包不建、不扫，口径不变）
    att = Attributor(doc, area) if any(f.get("object_bind") for f in fields) else None
    if att is not None and spec.get("object_table_scan"):
        att.scan_fields = [(f["key"], [norm(a) for a in (f.get("aliases") or []) + [f["key"]] if a])
                           for f in fields if f.get("object_bind") and f.get("mode", "numeric") == "numeric"]
    mentions = {f["key"]: [] for f in fields}
    for f in fields:
        key = f["key"]
        mode = f.get("mode", "numeric")
        target_unit = f.get("unit", "")
        obj_bind = bool(f.get("object_bind")) and att is not None
        section_cache = {}

        def emit(m, mstart, text, p, _key=key):
            """一条段落取值：object_bind 的先判归属（keep 记对象与依据 / drop 排除 / pending 转待核实）。"""
            if not obj_bind:
                mentions[_key].append(m)
                return
            m["condition"] = _condition(text, mstart)
            m["_text"] = text
            got = att.attribute(text, mstart)
            if got is None:                               # 段落里没有对象证据：看章节路径（只作补充）
                if p.get("section") not in section_cache:
                    section_cache[p.get("section")] = att.by_section(p.get("section"))
                got = section_cache[p.get("section")]
            verdict, obj, basis, reason = got
            if verdict == "pending":
                att.add_pending(_key, m, reason)
                return
            att.note(verdict, obj, basis)
            if verdict == "drop":
                return
            m.pop("_text", None)                         # 整段原文只留给待核实条目
            m["object"], m["object_basis"] = obj, basis
            if _key in _SUB_DAM_FIELDS:
                sent_lo = max([text.rfind(ch, 0, mstart) for ch in _SENT_END] + [-1]) + 1
                sub_hits = list(_SUB_DAM_RE.finditer(text, sent_lo, mstart)) or list(_SUB_DAM_RE.finditer(text, 0, mstart))
                if sub_hits:
                    m["sub_object"] = sub_hits[-1].group(1)
            mentions[_key].append(m)

        for pat in f.get("patterns", []):
            rx = re.compile(pat)
            for p in doc.get("paragraphs", []):
                text = p.get("text") or ""
                if not text.strip():
                    continue
                scope = [x.replace("{area}", re.escape(area)) for x in (f.get("scope_include") or [])]
                if scope and not any(re.search(x, text) for x in scope):
                    continue
                if f.get("scope_exclude") and any(re.search(x, text) for x in f["scope_exclude"]):
                    continue
                if f.get("require_context") and not any(c in text for c in f["require_context"]):
                    continue
                for mm in rx.finditer(text):
                    gd = mm.groupdict()
                    if mode == "text":
                        v = gd.get("t") or gd.get("v")
                        if not v or not str(v).strip():
                            continue
                        grp = "t" if gd.get("t") is not None else "v"
                        if any(x in str(v) for x in f.get("value_exclude", [])):
                            continue
                        start, end = mm.start(grp), mm.end(grp)
                        emit({
                            "loc": p["pid"], "ix": p.get("ix"), "kind": p.get("kind"),
                            "raw": str(v).strip(), "rawnum": None, "unit": "",
                            "nvalue": None, "value": str(v).strip(), "mode": "text",
                            "source": "paragraph", "text": mm.group(0),
                            "snippet": text[max(0, start - 22):min(len(text), end + 22)],
                        }, mm.start(), text, p)
                        continue
                    v = gd.get("v")
                    if v is None or not str(v).strip():
                        continue
                    near = f.get("near_exclude") or []
                    near_win = int(f.get("near_window", 24))
                    # 子口径：匹配点前面紧挨着“高程以下/其中/圩内”这类分项标记，说明是对象的某个分项而不是总量
                    # （瓦埠湖 P0403：“25.0m以下耕地面积为48.7万亩，其中20.0m以下分布耕地3.1万亩”）。
                    if near and any(re.search(x, text[max(0, mm.start() - near_win):mm.start()]) for x in near):
                        continue
                    ug = gd.get("u")
                    u = (ug or target_unit or "").strip()
                    start, end = mm.start("v"), (mm.end("u") if ug else mm.end("v"))
                    snippet = text[max(0, start - 22):min(len(text), end + 22)]
                    if mode == "mentions":
                        # 多值水文成果：保留原文写法（可能是“5～10年一遇”这类范围串），不聚成单一对错
                        emit({
                            "loc": p["pid"], "ix": p.get("ix"), "kind": p.get("kind"),
                            "raw": text[start:end], "rawnum": str(v).strip(), "unit": u,
                            "nvalue": None, "value": str(v).strip(), "mode": "mentions",
                            "source": "paragraph", "text": mm.group(0), "snippet": snippet,
                        }, mm.start(), text, p)
                        continue
                    # numeric
                    num = _numeric_or_none(v)
                    if num is None:
                        continue
                    try:
                        nv = unit_convert(num, u, target_unit) if unit_convert else (num if u == target_unit else None)
                    except Exception:
                        continue
                    if nv is None:
                        continue
                    mention = {
                        "loc": p["pid"], "ix": p.get("ix"), "kind": p.get("kind"),
                        "raw": text[start:end], "rawnum": str(v).strip(), "unit": u,
                        "nvalue": round(float(nv), 8), "value": num, "mode": "numeric",
                        "source": "paragraph", "text": mm.group(0), "snippet": snippet,
                    }
                    if str(gd.get("q") or "") in APPROX_WORDS:     # 只在约数时写这个键，其余提及的结构不变
                        mention["approx"] = True
                    emit(mention, mm.start(), text, p)              # 归属按指标关键词所在的位置判
        # 水库字段的表格取值（包里声明了 object_table_scan 才扫）：表头是对象名的按列归属，其余特性表转待核实
        if obj_bind and mode == "numeric" and spec.get("object_table_scan"):
            mentions[key].extend(att.table_mentions(doc, f, key))
        # table rules（只服务 numeric 字段；表内数值已按字段目标单位解读）
        if mode == "numeric":
            for tr in f.get("table_rules", []):
                for t in doc.get("tables", []):
                    caption = t.get("caption") or ""
                    if tr["caption_hint"] not in norm(caption):
                        continue
                    grid = t.get("grid") or []
                    if not grid:
                        continue
                    ncol = max(len(r) for r in grid)
                    hdr_rows = grid[:2]
                    headers = []
                    for ci in range(ncol):
                        parts = [str(r[ci]) for r in hdr_rows if ci < len(r) and r[ci] not in (None, "")]
                        headers.append(re.sub(r"\s+", "", "".join(parts)))
                    col_idxs = [ci for ci, h in enumerate(headers) if re.search(tr["col_match"], h)]
                    if not col_idxs:
                        for ci in range(ncol):
                            for r in hdr_rows:
                                if ci < len(r) and r[ci] is not None and re.search(tr["col_match"], norm(str(r[ci]))):
                                    col_idxs.append(ci)
                                    break
                    row_idx = None
                    for ri, row in enumerate(grid):
                        cells = [norm(str(c)) if c is not None else "" for c in row[:3]]
                        if any(re.match(tr["row_match"], c) for c in cells):
                            row_idx = ri
                            break
                    if row_idx is None:
                        continue
                    for ci in col_idxs:
                        if ci >= len(grid[row_idx]):
                            continue
                        cell = grid[row_idx][ci]
                        if cell is None or not re.search(r"\d", str(cell)):
                            continue
                        raw = str(cell).strip()
                        mnum = re.search(r"-?\d+(?:\.\d+)?", raw)
                        if not mnum:
                            continue
                        v = mnum.group(0)
                        nv = float(v)
                        rowlabel = "/".join([str(c) for c in grid[row_idx] if c not in (None, "")])
                        mentions[key].append({
                            "loc": t["tid"], "raw": raw, "rawnum": v, "unit": target_unit,
                            "nvalue": round(nv, 8), "value": float(v), "mode": "numeric",
                            "source": "table", "row": row_idx, "col": ci,
                            "rowlabel": rowlabel, "colheader": headers[ci] if ci < len(headers) else "",
                            "caption": caption,
                            "snippet": f"{caption} / {rowlabel} / {headers[ci] if ci < len(headers) else ''} = {raw}",
                        })
    if att is not None:
        # 归属器和审计挂在规格上：facts.py 的入口写 fact_attribution.json，两遍模型候选入口复用同一个归属器；
        # 别的调用方（数字三检验的重扫）不用管
        spec["_attributor"] = att
        spec["_attribution"] = att.report()
        spec["_pending_by_field"] = {k: sum(1 for x in att.pending if x["field"] == k) for k in mentions}
    return mentions


def _info_fact(ms, f, fact):
    """text / mentions 模式的只展现事实（不做单值对错裁决）。"""
    mode = f.get("mode", "text")
    groups = {}
    for m in ms:
        k = (norm(str(m.get("value"))), str(m.get("unit", "")))
        g = groups.setdefault(k, {"value": m.get("value"), "raw": str(m.get("value")),
                                  "unit": m.get("unit", ""), "count": 0, "mentions": []})
        g["count"] += 1
        g["mentions"].append(m)
    clusters = sorted(groups.values(), key=lambda c: (-c["count"], str(c["raw"])))
    top = clusters[0]
    fact["value"] = top["value"]
    fact["status"] = "identity" if mode == "text" else "reference_multi"
    fact["conf"] = 0.5
    fact["adopted"] = False
    fact["mention_count"] = len(ms)
    fact["distinct"] = len(clusters)
    fact["clusters"] = []
    for c in clusters:
        locs = sorted({str(m["loc"]) for m in c["mentions"]})
        fact["clusters"].append({"value": c["value"], "raw": c["raw"], "unit": c["unit"],
                                 "count": c["count"], "locs": locs,
                                 "alls": [{"loc": m["loc"], "raw": m["raw"]} for m in c["mentions"]]})
    fact["mentions"] = sorted(ms, key=lambda m: str(m["loc"]))
    return fact


def build_facts(mentions_by_key, spec):
    facts, conflicts = [], []
    for f in spec["fields"]:
        key = f["key"]
        mode = f.get("mode", "numeric")
        ms = mentions_by_key.get(key, [])
        fact = {"key": key, "layer": f.get("layer", ""), "unit": f.get("unit", ""),
                "mode": mode, "aliases": f.get("aliases", []),
                "policy": f.get("policy", "comment_on_conflict"),
                "value": None, "conf": 0.0, "status": "no_mention",
                "mentions": [], "clusters": []}
        pend = int((spec.get("_pending_by_field") or {}).get(key) or 0)
        if pend:
            fact["pending_count"] = pend          # 归属判断不了、转待核实的取值数：不参与下面的比对
        if not ms:
            facts.append(fact)
            continue
        if mode in ("text", "mentions"):
            facts.append(_info_fact(ms, f, fact))
            continue
        clusters = cluster_mentions(ms)
        for c in clusters:
            c["count"] = len(c["mentions"])
            c["value"] = c["rep_value"]
            c["raw"] = c["rep_raw"]
        clusters.sort(key=lambda c: (-c["count"], -dec_places(c["rep_raw"]), c["rep_value"]))
        top = clusters[0]
        total = len(ms)
        has_majority = len(clusters) > 1 and top["count"] >= 2 and top["count"] * 2 > total
        if len(clusters) == 1:
            status = "consistent" if total >= 2 else "single"
            conf = 0.99 if total >= 2 else 0.85
        elif has_majority:
            status = "conflict_majority"
            conf = 0.93
        else:
            status = "conflict_tie"
            conf = 0.5
        fact["value"] = top["value"]
        fact["status"] = status
        fact["conf"] = conf
        fact["adopted"] = len(clusters) == 1 or has_majority
        fact["mention_count"] = total
        for c in clusters:
            c["locs"] = sorted({str(m["loc"]) for m in c["mentions"]})
            c["alls"] = [{"loc": m["loc"], "raw": m["raw"]} for m in c["mentions"]]
        fact["clusters"] = [{"value": c["value"], "raw": c["rep_raw"], "count": c["count"],
                             "locs": c["locs"], "alls": c["alls"],
                             **({"approx": sum(1 for m in c["mentions"] if m.get("approx"))}
                                if any(m.get("approx") for m in c["mentions"]) else {})}
                            for c in clusters]
        if f.get("object_bind"):
            # 取值前的限定语（“下游十年一遇”“原设计”…）：冲突是不是工况不同，读的人一眼能看到
            for c, cluster in zip(fact["clusters"], clusters):
                conds = [x for x in dict.fromkeys(str(m.get("condition") or "") for m in cluster["mentions"]) if x]
                if conds:
                    c["conditions"] = conds[:6]
                subs = sorted({str(m.get("sub_object") or "") for m in cluster["mentions"] if m.get("sub_object")})
                if subs:
                    c["sub_objects"] = subs
        # 同一水库的不同分建筑物（主坝 / Ⅰ副坝 / Ⅱ副坝 / Ⅲ副坝等）：各簇分建筑物两两互斥时不构成冲突
        sub_disjoint = False
        if len(clusters) > 1 and key in _SUB_DAM_FIELDS:
            sub_sets = [{str(m.get("sub_object") or "") for m in c["mentions"] if m.get("sub_object")} for c in clusters]
            if all(sub_sets) and sum(len(s) for s in sub_sets) == len(set().union(*sub_sets)):
                sub_disjoint = True
                fact["status"] = "sub_object_multi"
                fact["adopted"] = False
                fact["conf"] = 0.85
        if ms and all(m.get("approx") for m in ms):
            fact["approx_only"] = True       # 全部提及都是约数：事实卡的值只是量级，不能当精确值用
        for c in clusters:
            role = "majority" if (c is top and (len(clusters) == 1 or has_majority)) else ("minority" if len(clusters) > 1 else "only")
            if len(clusters) > 1 and c is not top:
                role = "minority"
            for m in c["mentions"]:
                mm = dict(m)
                mm["role"] = role
                fact["mentions"].append(mm)
        fact["mentions"].sort(key=lambda m: str(m["loc"]))
        facts.append(fact)
        if len(clusters) > 1 and f.get("policy") != "info" and not sub_disjoint:
            target_u = f.get("unit", "")
            def _fmt_cluster(cl):
                raw_s = cl["raw"]
                orig_u = next((str(m.get("unit") or "") for m in cl["mentions"] if m.get("unit")), "")
                raw_n = _numeric_or_none(raw_s)
                if orig_u and orig_u != target_u and raw_n is not None and abs(raw_n - float(cl["value"])) > 1e-6 * max(1.0, abs(float(cl["value"]))):
                    return f"{raw_s}{orig_u}（折合{cl['value']:g}{target_u}）"
                return f"{raw_s}{target_u}"
            conflict = {"key": key, "unit": target_u, "policy": f.get("policy", "comment_on_conflict"),
                        "status": status, "has_majority": has_majority,
                        "majority_value": top["value"] if has_majority else None,
                        "majority_count": top["count"] if has_majority else None,
                        "total": total, "clusters": fact["clusters"],
                        "summary": f"{key}出现{len(clusters)}种取值：" + "；".join(
                            f"{_fmt_cluster(c)}（{c['count']}处：{'、'.join(c['locs'])}）" for c in clusters)}
            conflicts.append(conflict)
    return facts, conflicts


def _norm_text(x):
    return re.sub(r"\s+", "", str(x if x is not None else ""))


def _same_field_value(mentions, key, base):
    """候选并集去重：同字段、同定位、同值（数值按目标单位归一）才视为同一处证据。

    两遍模型往往会命中同一句；确定性正则也可能已抽到同一处。直接 append 会凭空
    放大 mention_count / 多数派计数，所以只并集新增证据，重复项在日志里记
    confirmed_already_present（已回扫确认，不重复计入）。
    """
    for m in mentions.get(key) or []:
        if m.get("loc") != base.get("loc"):
            continue
        if base.get("mode") == "numeric":
            a = m.get("nvalue", m.get("value"))
            try:
                a, b = float(a), float(base.get("nvalue"))
                if abs(a - b) <= 1e-7 * max(1.0, abs(b)):
                    return True
            except (TypeError, ValueError):
                pass
        else:
            mv = m.get("value")
            if mv is None:
                mv = m.get("raw")
            if _norm_text(mv) == _norm_text(base.get("value")):
                return True
    return False


def add_candidates(doc, spec, mentions, paths):
    """两遍模型候选回扫：逐字验证 loc/quote/value，取并集并去重后再采纳。

    ``paths`` 可为一个路径或两个（pass1/pass2）路径。返回逐条日志：
    accepted=True/appended=True 表示回扫通过并新增一条证据；accepted=True/
    appended=False 表示回扫通过但该处证据已存在（确定性抽取或另一遍已给出）。
    """
    if isinstance(paths, (str, Path)):
        paths = [paths]
    log = []
    fields_by_key = {f["key"]: f for f in spec["fields"]}
    ps = {p.get("pid"): p for p in doc.get("paragraphs", [])}
    for path in paths:
        path = Path(path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw.get("candidates") if isinstance(raw, dict) else raw
        stem = path.stem.lower()
        pass_label = "pass1" if "pass1" in stem else ("pass2" if "pass2" in stem else "candidates")
        for i, c in enumerate(items or []):
            key = c.get("field") or c.get("key")
            loc = c.get("loc") or c.get("pid")
            quote = c.get("quote") or ""
            val = c.get("value")
            u = c.get("unit") or ""
            rec = {"file": path.name, "pass": pass_label, "index": i, "field": key,
                   "loc": loc, "quote": quote, "value": val, "unit": u,
                   "accepted": False, "appended": False, "reason": ""}
            f = fields_by_key.get(key)
            if not f:
                rec["reason"] = "unknown_field"
                log.append(rec); continue
            p = ps.get(loc)
            if not p:
                rec["reason"] = "loc_not_found"
                log.append(rec); continue
            text = p.get("text") or ""
            if not quote or quote not in text:
                rec["reason"] = "quote_not_found"
                log.append(rec); continue
            if val is None or str(val) not in quote:
                rec["reason"] = "value_not_in_quote"
                log.append(rec); continue
            mode = f.get("mode", "numeric")
            target_unit = f.get("unit", "")
            base = {"loc": loc, "ix": p.get("ix"), "kind": p.get("kind"), "raw": str(val),
                    "rawnum": str(val), "unit": u or target_unit, "source": "model_candidate_confirmed",
                    "text": quote, "snippet": quote[:240], "candidate": True}
            if mode in ("text", "mentions"):
                base.update(value=str(val), nvalue=None, mode=mode)
            else:
                num = _numeric_or_none(val)
                if num is None:
                    rec["reason"] = "value_not_numeric"
                    log.append(rec); continue
                try:
                    nv = unit_convert(num, u or target_unit, target_unit)
                except Exception as e:
                    rec["reason"] = "unit_invalid: " + str(e)
                    log.append(rec); continue
                base.update(value=num, nvalue=round(nv, 8), unit=u or target_unit, mode="numeric")
            # object_bind 字段的候选同样要先判属于谁（与确定性抽取同一套归属），别家对象的候选不采纳
            att = spec.get("_attributor")
            if att is not None and f.get("object_bind"):
                qpos = text.find(quote)
                verdict, obj, basis, reason = att.attribute(text, qpos) or att.by_section(p.get("section"))
                if verdict == "pending":
                    m = {"loc": loc, "raw": str(val), "value": str(val), "unit": u, "condition": _condition(text, qpos)}
                    att.add_pending(key, m, reason)
                    rec["reason"] = "object_unresolved"
                    log.append(rec)
                    continue
                att.note(verdict, obj, basis)
                if verdict == "drop":
                    rec["reason"] = "other_object"
                    log.append(rec)
                    continue
                base["object"], base["object_basis"] = obj, basis
            rec["accepted"] = True
            if _same_field_value(mentions, key, base):
                # 可能是确定性正则已抽到，也可能是 pass2 与 pass1 命中同一处。
                rec["reason"] = "confirmed_already_present"
                log.append(rec); continue
            mentions.setdefault(key, []).append(base)
            rec["appended"] = True
            rec["reason"] = "confirmed_by_rescan"
            log.append(rec)
    return log


def write_md(facts, conflicts, path, attribution=None):
    lines = ["# 事实卡（fact card）", "",
             "| 层级 | 指标 | 值/高频写法 | 单位 | 状态 | 出现 | 高频写法 / 依据位置 |",
             "|---|---|---|---|---|---|---|"]
    for f in facts:
        if f.get("mode") in ("text", "mentions") and f.get("clusters"):
            # 信息卡只列高频写法，不选取唯一“正确值”
            val = "；".join(f"{c.get('raw')}×{c.get('count')}" for c in f["clusters"][:3])
            if len(f["clusters"]) > 3:
                val += " 等"
            locs = f"共{f.get('distinct')}种写法/{f.get('mention_count',0)}处，原文位置见 facts.json"
        else:
            locs = "、".join(str(m["loc"]) for m in f["mentions"][:12]) or "—"
            if len(f["mentions"]) > 12:
                locs += f" 等{len(f['mentions'])}处"
            val = f["value"] if f["value"] is not None else "—"
            if f.get("approx_only"):
                val = f"约{val}"
        pend = f.get("pending_count")
        status = f"{f['status']}（另 {pend} 条待核实）" if pend else f["status"]
        lines.append(f"| {f.get('layer','')} | {f['key']} | {val} | {f['unit']} | {status} | {f.get('mention_count',0)} | {locs} |")
    lines.append("")
    lines.append("> 项目身份（identity）与水文成果（reference_multi）是原文信息卡，只罗列证据、不裁决对错；数值规模参数才参与冲突/修订判定。")
    lines.append("")
    if conflicts:
        lines.append("## 冲突明细")
        for c in conflicts:
            lines.append(f"- **{c['key']}**（{c['status']}）：{c['summary']}")
            cond = "；".join(f"{x.get('raw')}{c['unit']}←「{'」「'.join(x.get('conditions') or [])}」"
                            for x in c["clusters"] if x.get("conditions"))
            if cond:
                lines.append(f"  - 取值前的限定语（判断是不是工况不同）：{cond}")
    else:
        lines.append("未发现事实冲突。")
    if attribution and attribution.get("pending"):
        # 归属判断不了的取值：保留原文列在这里，不参与冲突判定，也不静默丢弃
        lines += ["", f"## 待核实的取值（{len(attribution['pending'])} 条，未参与冲突判定）", ""]
        if attribution.get("notice"):
            lines.append(f"> {attribution['notice']}")
            lines.append("")
        seen = {}
        for x in attribution["pending"]:
            seen.setdefault((x["field"], x["reason"]), []).append(x)
        for (field, reason), xs in seen.items():
            where = "、".join(f"{x['loc']}={x['raw']}" for x in xs[:8]) + (f" 等 {len(xs)} 处" if len(xs) > 8 else "")
            lines.append(f"- **{field}**：{reason}。{where}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", required=True, help="extract 目录（含 doc.json）")
    ap.add_argument("--pkg", default="hydro", help="检查包，可逗号分隔合并多包字段（如 hydro,reservoir）")
    ap.add_argument("--fields", default="")
    ap.add_argument("--area", default="两湖",
                    help="事实卡绑定的对象名，替换字段作用域里的 {area}（默认“两湖”即安徽样例；如 --area 瓦埠湖）")
    ap.add_argument("--out", default="")
    ap.add_argument("--candidates", nargs="+", action="extend", default=[],
                    help="两遍模型候选 JSON，可给多个文件（--candidates pass1.json pass2.json）；"
                         "每条 field/loc/quote/value/unit，必须逐字回扫命中才并入")
    a = ap.parse_args()
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ext = Path(a.extract)
    doc = json.loads((ext / "doc.json").read_text(encoding="utf-8"))
    if a.fields:
        spec = json.loads(Path(a.fields).read_text(encoding="utf-8"))
        spec["_area"] = a.area
    else:
        spec = load_spec(a.pkg)
        if spec is None:
            ap.error(f"找不到检查包的字段规格: {a.pkg}")
        spec["_area"] = a.area
    out = Path(a.out) if a.out else ext.parent / "facts"
    out.mkdir(parents=True, exist_ok=True)
    mentions = extract_mentions(doc, spec)
    cand_log = []
    if a.candidates:
        for cand_path in a.candidates:
            cand_log.extend(add_candidates(doc, spec, mentions, cand_path))
        (out / "fact_candidate_log.json").write_text(
            json.dumps(cand_log, ensure_ascii=False, indent=1), encoding="utf-8")
    facts, conflicts = build_facts(mentions, spec)
    attribution = spec.get("_attribution")
    (out / "facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "fact_conflicts.json").write_text(json.dumps(conflicts, ensure_ascii=False, indent=1), encoding="utf-8")
    if attribution is not None:
        (out / "fact_attribution.json").write_text(json.dumps(attribution, ensure_ascii=False, indent=1), encoding="utf-8")
    write_md(facts, conflicts, out / "facts.md", attribution)
    print(f"facts={len(facts)} conflicts={len(conflicts)} -> {out}")
    for f in facts:
        extra = f" pending={f['pending_count']}" if f.get("pending_count") else ""
        print(f"  [{f.get('layer','')}] {f['key']}: value={f['value']} {f['unit']} status={f['status']} mentions={f.get('mention_count',0)}{extra}")
    for c in conflicts:
        print("  CONFLICT", c["summary"][:300])
    if attribution is not None:
        if attribution.get("notice"):
            print("  [提示] " + attribution["notice"])
        if attribution.get("pending"):
            print(f"  [待核实] {len(attribution['pending'])} 条取值的归属判断不了，未参与冲突判定，"
                  f"涉及 {len(attribution['affected_fields'])} 个字段（见 fact_attribution.json）")
        print("  归属依据：" + "、".join(f"{k} {v} 条" for k, v in attribution["basis_counts"].items())
              + f"；归到别的对象而排除 {attribution['excluded_other_object']} 条")
    if a.candidates:
        acc = sum(1 for x in cand_log if x["accepted"])
        added = sum(1 for x in cand_log if x.get("appended"))
        print(f"  candidates: {acc}/{len(cand_log)} confirmed, {added} new evidence appended "
              f"(files={len(a.candidates)}; see fact_candidate_log.json)")


if __name__ == "__main__":
    main()
