# -*- coding: utf-8 -*-
"""postapply_check.py —— 写回后确定性终检一条龙（替代每轮手抄的 verify_output /
openxml_check / check_elements / integrity 四件套）。

写回（apply_track_changes.py）之后必须机械核一遍"修订到底写对了没有"。历史上 12 个
运行目录各写一份终检脚本，口径还各不相同；本脚本把**能确定判定的**全部固化：

  1. OpenXML 包体完整：所有 .xml/.rels 部件可解析；w:ins/w:del 都带 id+author；
  2. 段落总数：产出 docx 与源 docx 的正文顶层 w:p 数一致；
  3. accept 视图（全部 w:t，不含 del 里的）逐段 == 期望 newText；
  4. reject 视图（非 ins 的 w:t + delText）逐段 == 期望原文（original）——
     accept/reject 两个视图同时成立，才说明修订是"可逐条接受/拒绝"的真修订；
  5. 修订段数：产出里 accept≠reject 的段 == 期望里 newText≠原文 的段 **加上源文件自带的修订段**，
     且**段 id 集合逐一对应**（少写/多写都会指名道姓）；自带修订的段不写新修订，写回后必须
     原样不动（两个视图、每处 w:ins/w:del 的种类/id/作者/时间/文字都和源文件一致）；
  6. 批注：comments.xml 条数 == 期望 flag 条数 + 源文件自带批注条数，自带的那几条一条不少、
     内容不变；commentRangeStart/End/commentReference 与 comments.xml 的 id 集合对齐；
  7. run 级附加元素前后计数：w:tab / w:drawing / w:fldChar / w:bookmarkStart / m:oMath
     **总数与逐段计数都必须一致**——历史事故：重建段落时物理删掉过 OMML 公式与 _Toc 书签。

用法:
  python postapply_check.py <产出docx> <merged.json> [--src 源docx] [-o report.json] [--quiet]
  例: python postapply_check.py "6-xxx-校正修订.docx" final.json --src "src.docx" -o check.json

参数:
  <merged.json>  写回时喂给 apply_track_changes.py 的那份 json（**收口后请传 final.json**；
                 若还没跑 finalize.py 就传 merged.json）。每条 {id,paraIndex,original,newText,flag?}
  --src          写回前的源 docx（不给则跳过"段落总数/附加元素前后一致"两项，并告警；
                 也分不出源文件自带的修订与批注——它们会被当成"写了但期望没有"）
  -o             机器可读报告，默认 <产出docx 同目录>/<stem>.postapply-check.json
  --quiet        只打结论行

退出码: 0 全部通过；1 有硬失败（控制台指明是哪一项，报告里给出 id 明细）。
"""
import argparse
import json
import sys
import zipfile
from collections import Counter
from pathlib import Path

from docx import Document
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extract'))
from lib_docx import wt_text  # noqa: E402

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
M = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'
# run 级 / 段落级"附加元素"：重建段落时最容易被静默丢掉的几类
EXTRA_TAGS = [
    ('w:tab', W + 'tab'),
    ('w:drawing', W + 'drawing'),
    ('w:fldChar', W + 'fldChar'),
    ('w:bookmarkStart', W + 'bookmarkStart'),
    ('m:oMath', M + 'oMath'),
]


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding='utf-8')


def body_paras(doc):
    """正文顶层段落（与 extract_body_paragraphs.py 的 paraIndex 口径一致）。"""
    return [c for c in doc.element.body if c.tag == W + 'p']


def view_text(p, accept):
    """accept=True：全部 w:t（不含 del 里的、不含 delText）；
    accept=False：非 ins 的 w:t + delText（即"拒绝全部修订"后的文本）。
    与抽取、verify_revisions 同口径：tab/br/noBreakHyphen 折算成字符，文本框内容排除。"""
    out = []
    special = {W + 'tab': '\t', W + 'ptab': '\t', W + 'br': '\n', W + 'cr': '\n',
               W + 'noBreakHyphen': '-'}
    for t in p.iter():
        if not isinstance(t.tag, str):
            continue
        if t.tag not in (W + 't', W + 'delText') and t.tag not in special:
            continue
        is_deltext = (t.tag == W + 'delText')
        in_ins = in_del = in_box = False
        node = t
        while node is not None:
            if isinstance(node.tag, str):
                ln = etree.QName(node).localname
                if ln == 'ins':
                    in_ins = True
                elif ln == 'del':
                    in_del = True
                elif ln == 'txbxContent':
                    in_box = True
            node = node.getparent()
        if in_box:
            continue
        txt = special[t.tag] if t.tag in special else wt_text(t)
        if accept:
            if not is_deltext and not in_del:
                out.append(txt)
        else:
            if is_deltext or in_del:
                out.append(txt)
            elif not in_ins:
                out.append(txt)
    return ''.join(out)


def view_differs(p):
    """接受视图≠拒绝视图：这一段里有修订（不论是谁、什么时候写的）。"""
    return view_text(p, True).strip() != view_text(p, False).strip()


def rev_marks(p):
    """段内 w:ins/w:del 标记清单：(种类, id, 作者, 时间, 标记内文字)。
    源文件自带修订的段写回后要原样不动，拿它和源文件的逐项比。"""
    out = []
    for el in p.iter():
        if isinstance(el.tag, str) and el.tag in (W + 'ins', W + 'del'):
            txt = ''.join(t.text or '' for t in el.iter()
                          if isinstance(t.tag, str) and t.tag in (W + 't', W + 'delText'))
            out.append((etree.QName(el).localname, el.get(W + 'id'), el.get(W + 'author'),
                        el.get(W + 'date'), txt))
    return out


def comment_bag(docx_path):
    """comments.xml 里批注的多重集 {(id, 作者, 时间, 正文): 条数}；没有这个部件就是空集。"""
    z = zipfile.ZipFile(str(docx_path))
    if 'word/comments.xml' not in z.namelist():
        return Counter()
    com = etree.fromstring(z.read('word/comments.xml'))
    bag = Counter()
    for c in com.findall('.//' + W + 'comment'):
        txt = ''.join(t.text or '' for t in c.iter()
                      if isinstance(t.tag, str) and t.tag == W + 't')
        bag[(c.get(W + 'id'), c.get(W + 'author'), c.get(W + 'date'), txt)] += 1
    return bag


def extras_sig(paras):
    """返回 (总数 Counter, 逐段 [{tag: n}])。"""
    total = Counter()
    per = []
    for p in paras:
        row = {}
        for name, tag in EXTRA_TAGS:
            n = len(p.findall('.//' + tag))
            row[name] = n
            total[name] += n
        per.append(row)
    return total, per


def package_sanity(docx_path):
    """zip 内所有 xml/rels 可解析 + 修订属性完备。"""
    detail = {'parts': 0, 'malformed': [], 'ins': 0, 'del': 0, 'bad_attrs': [],
              'comment_refs': 0, 'comments': -1, 'comment_ids_aligned': False,
              'range_start': 0, 'range_end': 0}
    try:
        z = zipfile.ZipFile(str(docx_path))
    except Exception as e:
        detail['malformed'].append(('__zip__', str(e)[:120]))
        return detail
    names = z.namelist()
    detail['parts'] = len(names)
    for n in names:
        if n.endswith('.xml') or n.endswith('.rels'):
            try:
                etree.fromstring(z.read(n))
            except Exception as e:
                detail['malformed'].append((n, str(e)[:120]))
    if 'word/document.xml' in names:
        doc = etree.fromstring(z.read('word/document.xml'))
        ins = doc.findall('.//' + W + 'ins')
        dele = doc.findall('.//' + W + 'del')
        detail['ins'], detail['del'] = len(ins), len(dele)
        for el in ins + dele:
            if el.get(W + 'id') is None or not el.get(W + 'author'):
                detail['bad_attrs'].append((etree.QName(el).localname,
                                            el.get(W + 'id'), el.get(W + 'author')))
        refs = doc.findall('.//' + W + 'commentReference')
        detail['comment_refs'] = len(refs)
        detail['range_start'] = len(doc.findall('.//' + W + 'commentRangeStart'))
        detail['range_end'] = len(doc.findall('.//' + W + 'commentRangeEnd'))
        ref_ids = sorted(c.get(W + 'id') for c in refs)
        if 'word/comments.xml' in names:
            com = etree.fromstring(z.read('word/comments.xml'))
            cs = com.findall('.//' + W + 'comment')
            detail['comments'] = len(cs)
            com_ids = sorted(c.get(W + 'id') for c in cs)
            detail['comment_ids_aligned'] = (ref_ids == com_ids)
        else:
            # 没有 comments.xml：没有任何批注引用时就是 0 条批注——纯修订、无批注的产出本来就没有这个部件
            # （安徽 fast + polish 的回归在这里被误判：期望 0 条、记成 -1）。有引用却没有部件才是坏包，记 -1，各项核对都不过
            detail['comments'] = 0 if not ref_ids else -1
            detail['comment_ids_aligned'] = (not ref_ids)
    return detail


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument('docx')
    ap.add_argument('merged')
    ap.add_argument('--src', default='', help='写回前的源 docx（用于段落数/附加元素前后比对）')
    ap.add_argument('--summary', default='',
                    help='apply_track_changes 的 *.summary.json（默认自动找 <产出docx主干>.summary.json）。'
                         '用于把「保护清单/含特殊内容而有意跳过」的段从期望中排除，避免误判失败')
    ap.add_argument('-o', '--out', default='')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    out_docx = Path(args.docx).resolve()
    merged_path = Path(args.merged).resolve()
    src_docx = Path(args.src).resolve() if args.src else None
    if not out_docx.exists():
        print(f'✗ 产出 docx 不存在: {out_docx}')
        sys.exit(1)
    if not merged_path.exists():
        print(f'✗ merged/final json 不存在: {merged_path}')
        sys.exit(1)

    entries = load_json(merged_path)
    if not isinstance(entries, list):
        print(f'✗ {merged_path.name} 应为数组（rewrites 格式）')
        sys.exit(1)
    checks, failures, warnings = [], [], []

    def add(name, ok, detail, hard=True):
        checks.append({'name': name, 'ok': bool(ok), 'hard': bool(hard),
                       'detail': detail})
        if not ok:
            (failures if hard else warnings).append(name)
        if not args.quiet or not ok:
            mark = '✓' if ok else ('✗' if hard else '!')
            print(f'{mark} {name}: {detail}')

    print(f'产出: {out_docx.name}')
    print(f'期望: {merged_path.name}（{len(entries)} 条）')
    print(f'源文件: {src_docx.name if src_docx else "(未提供)"}')
    print('-' * 60)

    # ---- 1. OpenXML 包体 ----
    pkg = package_sanity(out_docx)
    ok = (not pkg['malformed'] and not pkg['bad_attrs']
          and pkg['comment_ids_aligned'] and pkg['range_start'] == pkg['comments']
          and pkg['range_end'] == pkg['comments'])
    add('openxml_package',
        ok,
        f'部件 {pkg["parts"]}，坏部件 {len(pkg["malformed"])}，w:ins {pkg["ins"]}，'
        f'w:del {pkg["del"]}，属性缺失 {len(pkg["bad_attrs"])}，'
        f'批注定义 {pkg["comments"]} / 引用 {pkg["comment_refs"]} / 锚点 '
        f'{pkg["range_start"]}→{pkg["range_end"]}，id 对齐={pkg["comment_ids_aligned"]}'
        + (f'；坏部件 {pkg["malformed"][:3]}' if pkg['malformed'] else ''))
    if pkg['malformed']:
        warnings.append('malformed_parts')

    # ---- 打开 docx ----
    try:
        doc = Document(str(out_docx))
    except Exception as e:
        add('open_docx', False, f'python-docx 打不开: {e}')
        save_json(Path(args.out) if args.out else out_docx.with_name(
            out_docx.stem + '.postapply-check.json'),
            {'tool': 'postapply_check.py', 'ok': False, 'checks': checks,
             'failures': failures, 'warnings': warnings})
        print('\n结论: 产出 docx 打不开，终检中止')
        sys.exit(1)
    out_paras = body_paras(doc)
    add('open_docx', True, f'正文顶层段落 {len(out_paras)}')

    # ---- 2. 段落总数（需 --src）----
    if src_docx and src_docx.exists():
        src_doc = Document(str(src_docx))
        src_paras = body_paras(src_doc)
        add('paragraph_count', len(src_paras) == len(out_paras),
            f'源 {len(src_paras)} → 产出 {len(out_paras)}'
            + ('' if len(src_paras) == len(out_paras) else '（段落总数变了！）'))
    else:
        add('paragraph_count', True, '未提供 --src，跳过（建议补上）', hard=False)
        warnings.append('paragraph_count_skipped')

    # ---- 3/4. accept / reject 双视图逐段比对 ----
    # 写回阶段会有意跳过两类段（保护清单 / 段落含特殊内容），它们的 accept 视图必然仍是原文；
    # 若不排除，会被误判成"期望有但未写"。优先从 apply 的 summary.json 里取这份跳过名单。
    skip_ids = set()
    summ_path = Path(args.summary) if args.summary else \
        out_docx.with_name(out_docx.stem + '.summary.json')
    if summ_path.exists():
        try:
            sm = json.loads(summ_path.read_text(encoding='utf-8'))
            for r in (sm.get('skipReasons') or []):
                head = str(r).split()[0] if str(r).split() else ''
                if head.startswith('id') and len(head) > 2:
                    tok = head[2:]            # id 可能是 I0237 / POL-12 这样的字符串
                    skip_ids.add(tok)
                    if tok.isdigit():
                        skip_ids.add(int(tok))
            add('apply_summary', True,
                f'{summ_path.name}：写回有意跳过 {len(skip_ids)} 段（已从期望中排除）', hard=False)
        except Exception as e:
            warnings.append('apply_summary_unreadable')
            add('apply_summary', True, f'{summ_path.name} 读取失败，忽略: {e}', hard=False)
    else:
        warnings.append('apply_summary_missing')
        add('apply_summary', True,
            f'未找到 {summ_path.name}；若用了保护清单，accept_view/revision_count 可能误报（可加 --summary）',
            hard=False)

    acc_bad, rej_bad, exp_changed, act_changed = [], [], [], []
    idx_seen, plan_idx = {}, set()
    for e in entries:
        pid, idx = e.get('id'), e.get('paraIndex')
        o = e.get('original')
        nt = e.get('newText')
        if pid is None or not isinstance(idx, int):
            acc_bad.append((pid, 'entry 缺 id/paraIndex'))
            continue
        if idx in idx_seen:
            acc_bad.append((pid, f'paraIndex {idx} 与 id{idx_seen[idx]} 重复'))
            continue
        idx_seen[idx] = pid
        if pid in skip_ids:
            continue                        # 写回阶段有意跳过：不参与双视图与修订计数
        if not (0 <= idx < len(out_paras)):
            acc_bad.append((pid, f'paraIndex {idx} 越界'))
            continue
        plan_idx.add(idx)                   # 进了修订计划、也没被写回阶段跳过的段
        p = out_paras[idx]
        av = view_text(p, True).strip()
        rv = view_text(p, False).strip()
        exp_nt = (nt or '').strip()
        exp_o = (o or '').strip()
        if av != exp_nt:
            acc_bad.append((pid, f'accept≠newText exp={exp_nt[:40]!r} got={av[:40]!r}'))
        if rv != exp_o:
            rej_bad.append((pid, f'reject≠original exp={exp_o[:40]!r} got={rv[:40]!r}'))
        if exp_nt != exp_o:
            exp_changed.append(pid)
            if av != rv:
                act_changed.append(pid)
    add('accept_view', not acc_bad,
        f'不匹配 {len(acc_bad)} 段' + (f'，前 6: {[x[0] for x in acc_bad[:6]]}' if acc_bad else ''))
    if acc_bad:
        print('    例: ' + '; '.join(str(x[1]) for x in acc_bad[:3]))
    add('reject_view', not rej_bad,
        f'不匹配 {len(rej_bad)} 段' + (f'，前 6: {[x[0] for x in rej_bad[:6]]}' if rej_bad else ''))
    if rej_bad:
        print('    例: ' + '; '.join(str(x[1]) for x in rej_bad[:3]))

    # ---- 5. 修订段数 ----
    # 源文件自带的修订（作者还没接受的旧修订、别人留的删改）不是本次写的：产出里这些段 accept≠reject
    # 本来就成立。给了 --src 就把它们从源文件里认出来：期望 = 计划段 ∪ 自带段，逐一对应、不少不多；
    # 自带段不写新修订，写回后必须原样不动（2026-12-20 瓦埠湖/溪山全新目录 --polish yes 实测：
    # 自带的修订、批注被当成"写了但期望没有"）。
    actual_all_changed = [i for i, p in enumerate(out_paras) if view_differs(p)]
    lbl = lambda i: idx_seen[i] if i in plan_idx else f"ix{i}"
    exp_set, act_set = set(exp_changed), {lbl(i) for i in actual_all_changed}
    pre_idx, pre_bad = [], []
    has_src = bool(src_docx and src_docx.exists())
    if has_src:
        pre_idx = [i for i in range(min(len(src_paras), len(out_paras)))
                   if i not in plan_idx and view_differs(src_paras[i])]
        exp_set |= {f"ix{i}" for i in pre_idx}
        for i in pre_idx:
            sp, op = src_paras[i], out_paras[i]
            if (view_text(sp, True) != view_text(op, True)
                    or view_text(sp, False) != view_text(op, False)
                    or rev_marks(sp) != rev_marks(op)):
                pre_bad.append(i)
    only_exp = sorted(exp_set - act_set, key=str)
    only_act = sorted(act_set - exp_set, key=str)
    pre_lbl = {f"ix{i}" for i in pre_idx}
    miss_pre = [x for x in only_exp if x in pre_lbl]
    miss_plan = [x for x in only_exp if x not in pre_lbl]
    add('revision_count',
        len(exp_set) == len(actual_all_changed) and not only_exp and not only_act,
        f'期望修订 {len(exp_changed)} 段' + (f' + 源文件自带 {len(pre_idx)} 段' if pre_idx else '')
        + f'，实际修订 {len(actual_all_changed)} 段'
        + (f'；期望有但未写: {miss_plan[:8]}' if miss_plan else '')
        + (f'；源文件自带的修订不见了: {miss_pre[:8]}' if miss_pre else '')
        + (f'；写了但期望没有: {only_act[:8]}' if only_act else ''))
    if pre_idx:
        add('pre_existing_revisions', not pre_bad,
            f'源文件自带修订 {len(pre_idx)} 段，写回后原样保留' if not pre_bad else
            f'源文件自带修订 {len(pre_idx)} 段，写回后被改动 {len(pre_bad)} 段: {pre_bad[:8]}')

    # ---- 6. 批注 ----
    def _has_flag(e):
        if str(e.get('flag') or '').strip():
            return True
        fl = e.get('flags')
        return isinstance(fl, list) and any(str(x).strip() for x in fl)

    exp_flags = [e.get('id') for e in entries if _has_flag(e)]
    n_com = pkg['comments']
    # 源文件自带的批注（作者批注、既有修订的依据批注）同样不是本次加的：条数 = 源文件原有 + 本次 flag，
    # 自带的那些一条不少、内容不变（按 id、作者、时间、正文逐条对）
    src_com = comment_bag(src_docx) if has_src else Counter()
    com_lost = src_com - comment_bag(out_docx)
    n_exp_com = len(exp_flags) + sum(src_com.values())
    lost_ids = sorted({k[0] for k in com_lost}, key=str)
    add('comments_count', n_com == n_exp_com and not com_lost,
        f'期望 flag {len(exp_flags)} 条' + (f' + 源文件自带 {sum(src_com.values())} 条' if src_com else '')
        + f'，产出批注 {n_com} 条'
        + ('' if n_com == n_exp_com else f'；差额 {n_exp_com - n_com}')
        + (f'；源文件自带的批注被改动或丢失 {len(com_lost)} 条: {lost_ids[:6]}' if com_lost else ''))

    # ---- 7. run 级附加元素前后一致 ----
    if has_src:
        tot_s, per_s = extras_sig(src_paras)
        tot_o, per_o = extras_sig(out_paras)
        tot_diff = {k: (tot_s[k], tot_o[k]) for k in tot_s if tot_s[k] != tot_o[k]}
        n = min(len(per_s), len(per_o))
        per_diff = []
        for i in range(n):
            for k in per_s[i]:
                if per_s[i][k] != per_o[i][k]:
                    per_diff.append((i, k, per_s[i][k], per_o[i][k]))
        add('extras_count', not tot_diff and not per_diff,
            '总数 ' + ' '.join(f'{k}={tot_o[k]}' for k, _ in EXTRA_TAGS) + '；'
            + ('前后一致' if not tot_diff else f'总数变化 {tot_diff}')
            + (f'；逐段变化 {len(per_diff)} 处（例 {per_diff[:3]}）' if per_diff else '；逐段一致'))
    else:
        add('extras_count', True, '未提供 --src，跳过（历史事故：OMML/书签被静默删除）', hard=False)
        warnings.append('extras_count_skipped')

    # ---- 汇总 ----
    report = {
        'tool': 'postapply_check.py',
        'version': 1,
        'ok': not failures,
        'docx': str(out_docx),
        'merged': str(merged_path),
        'src': str(src_docx) if src_docx else '',
        'expected_changed': len(exp_changed),
        'pre_existing_revisions': pre_idx,
        'pre_existing_revisions_changed': pre_bad,
        'actual_changed': len(actual_all_changed),
        'expected_flags': len(exp_flags),
        'pre_existing_comments': sum(src_com.values()),
        'pre_existing_comments_lost': lost_ids,
        'expected_comments': n_exp_com,
        'comments': n_com,
        'accept_mismatch': [{'id': p, 'detail': d} for p, d in acc_bad],
        'reject_mismatch': [{'id': p, 'detail': d} for p, d in rej_bad],
        'changed_missing': only_exp,
        'changed_extra': only_act,
        'checks': checks,
        'failures': failures,
        'warnings': warnings,
    }
    out = Path(args.out) if args.out else out_docx.with_name(
        out_docx.stem + '.postapply-check.json')
    save_json(out, report)

    print('-' * 60)
    if failures:
        print(f'✗ 终检失败：{failures}')
        if 'revision_count' in failures or 'accept_view' in failures:
            print('  提示：若你传的是 merged.json 而写回用的是收口后的 final.json，'
                  '两者条数会不一致——请传写回时实际使用的那份。')
        if not has_src and {'revision_count', 'comments_count'} & set(failures):
            print('  提示：未提供 --src，分不出源文件自带的修订与批注——补 --src 再检。')
        print(f'报告 → {out}')
        sys.exit(1)
    print(f'✓ 终检通过：修订 {len(actual_all_changed)} 段' + (f'（含源文件自带 {len(pre_idx)} 段）' if pre_idx else '')
          + f' / 批注 {n_com} 条' + (f'（含源文件自带 {sum(src_com.values())} 条）' if src_com else '')
          + ' / 双视图一致 / 附加元素一致')
    print(f'报告 → {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
