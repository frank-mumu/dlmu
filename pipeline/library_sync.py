"""采集素材库 ↔ 团队资料库 双向同步。

- sync-to（默认）：把本地 SQLite raw_items 按主题镜像成资料库文档（每主题一篇，
  按日期分节：标题+正文+原文链接），团队可浏览、复核报告可引用、跨电脑可访问。
- sync-from（--from-library）：把资料库里各主题文档读回本地 SQLite（按标题/URL 去重），
  实现「换一台电脑也能取数据生成文案」。

资料库结构：团队空间「考研内容工作室」→ 文件夹「采集素材库」→ 素材库 · <主题名>(每主题一篇)。
主题→文档节点 的映射存在 outputs/library_docs.json（新机器首跑会按标题搜索找回或新建）。
"""
import glob
import json
import os
import re
import subprocess
from datetime import datetime

from .config import settings  # noqa: F401  触发 .env 加载
from .storage import repo, session_scope

LIB = ("/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/"
       "resources/plugins/workbuddy-builtin/skills/library")
SPACE_ID = "Z6YZ1A7DvhUGhl5I2BH7hK"          # 团队空间「考研内容工作室」
FOLDER_TITLE = "采集素材库"
MAP_PATH = os.path.join(settings.output_dir, "library_docs.json")
THEME_CN_FALLBACK = {"_base": "基础数据"}


def _sh(args, timeout=120):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return (r.stdout or "") + (r.stderr or "")


def _load_map():
    if os.path.exists(MAP_PATH):
        try:
            return json.load(open(MAP_PATH, encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_map(m):
    os.makedirs(os.path.dirname(MAP_PATH), exist_ok=True)
    json.dump(m, open(MAP_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def _doc_script():
    """资料库 skill v0.7.1 起文档读写统一走 doc/scripts/document.py。"""
    return f"{LIB}/doc/scripts/document.py"


def _find_node_by_title(title, parent_id=None):
    """按标题在空间/指定父节点下查找节点，返回 node_id 或 None。

    旧接口 space.searcher.search-nodes 已在 skill v0.7.1 移除，改为 list-nodes 遍历。
    """
    def _list(parent):
        args = ["python3", f"{LIB}/space_api.py", "space.workspace.list-nodes",
                "--space-id", SPACE_ID, "--limit", "100"]
        if parent:
            args += ["--parent-node-id", parent]
        out = _sh(args)
        try:
            data = json.loads(out[out.index("{"):])
        except Exception:
            return []
        return data.get("data", {}).get("nodes") or []

    roots = _list(parent_id) if parent_id else []
    queue = list(roots)
    seen = 0
    while queue and seen < 200:
        n = queue.pop(0)
        seen += 1
        if n.get("title") == title:
            return n.get("id") or n.get("nodeId") or n.get("nodeBlockId")
        if n.get("kind") == "folder":
            queue.extend(_list(n.get("id")))
    return None


def _ensure_folder(m):
    """确保「采集素材库」文件夹存在（有映射→校验；无→搜索→新建）。"""
    fid = m.get("folder")
    if fid:
        info = _sh(["python3", f"{LIB}/space_api.py", "space.workspace.node-info",
                    "--node-id", fid])
        if '"kind":"folder"' in info.replace(" ", "") or '"kind": "folder"' in info:
            return fid
    fid = _find_node_by_title(FOLDER_TITLE)
    if not fid:
        out = _sh(["python3", f"{LIB}/manage/create_folder.py",
                   "--title", FOLDER_TITLE, "--space-id", SPACE_ID])
        # create_folder.py 可能输出 KS_FOLDER_CREATE 或 JSON（data.nodeBlockId）
        mm = re.search(r"KS_FOLDER_CREATE\t(\S+)\t", out)
        fid = mm.group(1) if mm else None
        if not fid:
            try:
                d = json.loads(out[out.index("{"):])
                fid = (d.get("data") or {}).get("nodeBlockId") or (d.get("data") or {}).get("id")
            except Exception:
                fid = None
    if fid:
        m["folder"] = fid
        _save_map(m)
    return fid


def _theme_doc_title(theme_key, theme_name):
    return f"素材库 · {THEME_CN_FALLBACK.get(theme_key, theme_name or theme_key)}"


def _ensure_theme_doc(m, folder_id, theme_key, theme_name):
    """取(或建)某主题的素材库文档（置于 采集素材库/<编号_主题名>/ 下）。"""
    docs = m.setdefault("themes", {})
    node = docs.get(theme_key)
    if node:
        info = _sh(["python3", f"{LIB}/space_api.py", "space.workspace.node-info",
                    "--node-id", node])
        if '"kind":"doc"' in info.replace(" ", "") or '"kind": "doc"' in info:
            return node
    # 主题子文件夹（编号_主题名），与图文创作库/outputs.cards 目录同名
    with session_scope() as session:
        from .storage import RawItem  # noqa: F401
        active = repo.active_themes(session)
    no = next((i for i, t in enumerate(active, 1) if t.key == theme_key), None)
    if theme_key == "_base":
        folder_title = "基础数据"
    elif no:
        folder_title = f"{no:02d}_{THEME_CN_FALLBACK.get(theme_key, theme_name)}"
    else:
        folder_title = THEME_CN_FALLBACK.get(theme_key, theme_name)
    sub = _sh(["python3", f"{LIB}/manage/create_folder.py",
               "--title", folder_title, "--space-id", SPACE_ID,
               "--parent-id", folder_id])
    mm = re.search(r"KS_FOLDER_CREATE\t(\S+)\t", sub)
    sub_id = mm.group(1) if mm else None
    if not sub_id:
        try:
            d = json.loads(sub[sub.index("{"):])
            sub_id = (d.get("data") or {}).get("nodeBlockId") or (d.get("data") or {}).get("id")
        except Exception:
            sub_id = None
    sub_id = sub_id or folder_id
    title = _theme_doc_title(theme_key, theme_name)
    node = _find_node_by_title(title, sub_id)
    if not node:
        content = f"# {title}\n\n> 由流水线自动维护，请勿手工编辑。"
        r = subprocess.run(
            ["python3", _doc_script(), "create", "--title", title,
             "--space-id", SPACE_ID, "--parent-id", sub_id, "--stdin"],
            input=content, capture_output=True, text=True, timeout=180)
        out = (r.stdout or "") + (r.stderr or "")
        try:
            d = json.loads(out[out.index("{"):])
            node = (d.get("data") or {}).get("nodeBlockId")
        except Exception:
            node = None
    if node:
        docs[theme_key] = node
        _save_map(m)
    return node


def build_theme_md(items, theme_key, theme_name):
    title = _theme_doc_title(theme_key, theme_name)
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M")
    lines = [f"# {title}", "",
             f"> 共 {len(items)} 条 ｜ 更新(UTC)：{now} ｜ 由流水线自动同步，请勿手工编辑。",
             "",
             "分节格式：`## [日期] 标题`，节内含 scope 与原文链接，供复核引用与换机恢复。", ""]
    for it in items:  # 旧→新
        fa = it.fetched_at
        day = fa.strftime("%Y-%m-%d") if hasattr(fa, "strftime") else str(fa or "")[:10]
        url = it.url or ""
        lines += [f"## [{day}] {it.title}",
                  f"- scope：{it.scope or '—'} ｜ 原文：{url or '—'}",
                  "",
                  (it.content or "").strip(),
                  ""]
    return "\n".join(lines)


def sync_to():
    """本地 SQLite → 资料库（每主题一篇，全量覆盖更新）。"""
    m = _load_map()
    folder = _ensure_folder(m)
    if not folder:
        return {"ok": False, "error": "采集素材库文件夹创建失败"}
    done, failed = [], []
    with session_scope() as session:
        from .storage import RawItem
        themes = {t.key: t.name for t in repo.active_themes(session)}
        groups = {}
        # 注意：不要加 limit 截断。sync 是"按主题全量镜像"，一旦截断，
        # 最新入库的素材会被静默丢弃（早期写成 limit(2000) 就漏过最后 85 条）。
        for it in (session.query(RawItem)
                   .order_by(RawItem.fetched_at.asc()).all()):
            groups.setdefault(it.theme_key or "_base", []).append(it)
    for key, items in groups.items():
        name = themes.get(key, THEME_CN_FALLBACK.get(key, key))
        node = _ensure_theme_doc(m, folder, key, name)
        if not node:
            failed.append(key)
            continue
        md = build_theme_md(items, key, name)
        tmp = "/tmp/_lib_sync.md"
        open(tmp, "w", encoding="utf-8").write(md)
        out = _sh(["python3", _doc_script(), "create",
                   "--node-id", node, "--content-file", tmp], timeout=300)
        ok = ('"overwrite_status":"overwritten"' in out.replace(" ", "")
              or "KS_DOC_CREATE" in out or "KS_USER_REPLY" in out)
        (done if ok else failed).append(
            {"theme": key, "items": len(items), "node": node})
    return {"ok": True, "synced": done, "failed": failed,
            "links": {k: f"https://www.workbuddy.cn/space/d/{v}"
                      for k, v in m.get("themes", {}).items()}}


def _strip_tags(x):
    return re.sub(r"\n{2,}", "\n", re.sub(r"<[^>]+>", "\n", x)).strip()


_MD_ESC = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|])")


def _unescape_md(x):
    """资料库会把 markdown 特殊字符转义存储(如 \\[)，读回时还原。"""
    return _MD_ESC.sub(r"\1", x)


def _parse_doc_sections(out):
    """解析 get_doc_reviews 输出（XML 块结构），返回 [{day,title,url,scope,content}]。

    兼容旧格式；新接口返回的 Markdown 走 _parse_md_sections。
    """
    lines = [ln for ln in out.splitlines() if not ln.startswith("KS_")]
    xml = "\n".join(lines)
    xml = re.sub(r"^---\n.*?\n---\n", "", xml, flags=re.S)   # 去 front-matter
    sections = []
    for part in re.split(r'<Heading[^>]*level="2"[^>]*>', xml)[1:]:
        head_xml, _, body_xml = part.partition("</Heading>")
        head = _unescape_md(_strip_tags(head_xml).replace("\n", " ").strip())
        m = re.match(r"\[([\d-]+)\]\s*(.+)", head, re.S)
        if not m:
            continue
        day, sec_title = m.group(1), m.group(2).strip()
        text = _unescape_md(_strip_tags(body_xml))
        url_m = re.search(r"原文：(\S+)", text)
        scope_m = re.search(r"scope：(\S+)", text)
        body = re.sub(r"^.*scope：.*$", "", text, flags=re.M).strip()
        if not sec_title:
            continue
        sections.append({
            "day": day, "title": sec_title,
            "url": url_m.group(1) if url_m and url_m.group(1) != "—" else None,
            "scope": scope_m.group(1) if scope_m else None,
            "content": body,
        })
    return sections


def _parse_md_sections(md):
    """解析 document.py read 返回的 Markdown（`## [日期] 标题` 分节）。"""
    md = _unescape_md(md)
    sections = []
    for part in re.split(r"^##\s+", md, flags=re.M)[1:]:
        head, _, body = part.partition("\n")
        m = re.match(r"\[([\d-]+)\]\s*(.+)", head.strip())
        if not m:
            continue
        day, sec_title = m.group(1), m.group(2).strip()
        text = body.strip()
        url_m = re.search(r"原文：(\S+)", text)
        scope_m = re.search(r"scope：(\S+)", text)
        lines = [ln for ln in text.splitlines()
                 if not re.match(r"^\s*-\s*scope：", ln)]
        sections.append({
            "day": day, "title": sec_title,
            "url": url_m.group(1) if url_m and url_m.group(1) != "—" else None,
            "scope": scope_m.group(1) if scope_m else None,
            "content": "\n".join(lines).strip(),
        })
    return sections


def _read_doc_markdown(node):
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        out = _sh(["python3", _doc_script(), "read", node, "--out", path],
                  timeout=300)
        data = None
        try:
            data = json.load(open(path, encoding="utf-8"))
        except Exception:
            try:
                data = json.loads(out[out.index("{"):])
            except Exception:
                return None
        return (data.get("data") or {}).get("markdown")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def sync_from():
    """资料库 → 本地 SQLite（换机恢复：按分节解析读回，去重入库）。"""
    m = _load_map()
    restored, new = 0, 0
    for theme_key, node in m.get("themes", {}).items():
        md = _read_doc_markdown(node)
        if not md:
            continue
        for sec in _parse_md_sections(md):
            restored += 1
            with session_scope() as session:
                _, created = repo.add_raw_item(
                    session, title=sec["title"], kind="web",
                    content=sec["content"], url=sec["url"],
                    theme_key=(None if theme_key == "_base" else theme_key),
                    scope=sec["scope"], source_id=None)
                if created:
                    new += 1
    return {"restored_sections": restored, "new_items": new}


def library_links():
    """theme_key → 资料库文档链接（供复核报告引用）。"""
    m = _load_map()
    return {k: f"https://www.workbuddy.cn/space/d/{v}"
            for k, v in m.get("themes", {}).items()}
