#!/usr/bin/env python3
"""Синхронизация id файлов Google Drive в data.json.

Если файл на диске заменили (новый id при том же имени в той же папке или
единственный новый файл того же типа в той же папке под другим именем),
находит замену по списку из Apps Script и правит id в data.json, затем
пересобирает сайт. Память «где лежал файл» — _src/paths.json,
число файлов в прошлом списке — _src/sync-state.json.

Коды выхода: 0 — всё в порядке (в том числе предупреждения о пропавших
файлах; о них заводится issue «Синк: пропавшие файлы»), 1 — ошибка или сработала защита, ничего не изменено.
"""
import json
import os
import re
import subprocess
import sys
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "data.json"
PATHS_PATH = ROOT / "paths.json"
STATE_PATH = ROOT / "sync-state.json"
MIN_ITEMS = 500
MIN_RATIO = 0.8        # новый список не меньше 80% прошлого
MAX_REPLACED = 5       # замен за один прогон
FOLDER_MIME = "application/vnd.google-apps.folder"


def norm(s):
    s = unicodedata.normalize("NFC", s or "")
    return re.sub(r"\s+", " ", s.strip().lower())


def fetch_index(url, key):
    full = url + ("&" if "?" in url else "?") + urllib.parse.urlencode({"key": key})
    req = urllib.request.Request(full, headers={"User-Agent": "arthouse-sync"})
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read().decode("utf-8")
    return json.loads(raw)


def read_text(p):
    return p.read_text(encoding="utf-8").replace("\r\n", "\n")


def write_text(p, s):
    p.write_text(s, encoding="utf-8", newline="\n")


def dump_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


def fail(msg):
    print(f"::error::sync: {msg}")
    return 1


def rec_of(c):
    return {"obj": c.get("objectFolder"), "parent": c.get("parentId"),
            "name": c.get("name"), "mime": c.get("mimeType")}


def find_replacement(rec, items, used):
    """Замена пропавшего файла: тот же объект и тип, id ещё нигде не используется.
    Сначала по имени; если имя сменили — единственный такой файл в той же папке.
    shortcut: в списке нет времени создания, «появился после пропажи» не проверяем;
    любой лишний неиспользуемый файл того же типа в папке делает замену неоднозначной."""
    mime = rec.get("mime")
    cands = [c for c in items
             if c.get("objectFolder") == rec.get("obj")
             and bool(c.get("isFolder")) == (mime == FOLDER_MIME)
             and c.get("mimeType") == mime
             and c["id"] not in used]
    named = [c for c in cands if norm(c.get("name")) == norm(rec.get("name"))]
    same = [c for c in named if c.get("parentId") == rec.get("parent")]
    if same:
        return same[0] if len(same) == 1 else None
    if named:
        return named[0] if len(named) == 1 else None
    renamed = [c for c in cands if c.get("parentId") == rec.get("parent")]
    return renamed[0] if len(renamed) == 1 else None


ISSUE_TITLE = "Синк: пропавшие файлы"


def gh(*args):
    cmd = ["gh", *args]
    if os.environ.get("GITHUB_REPOSITORY"):
        cmd += ["-R", os.environ["GITHUB_REPOSITORY"]]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def renamed_rows(mapping, where, paths):
    """Замены, где имя нового файла другое: их правильность — догадка."""
    return [(*where[old], paths[old]["name"], c["name"], c["id"]) for old, c in mapping.items()
            if norm(paths[old]["name"]) != norm(c["name"])]


RENAMED_HEAD = "## Заменено по другому имени — проверьте"


def sync_issue(lost, renamed=()):
    """Одна открытая issue. «Пропавшие» — список текущего прогона. «Заменено по
    другому имени» копится от прогона к прогону и уходит, только когда человек
    закрыл issue. Нет ни того, ни другого — синк закрывает issue сам.
    Работает только в GitHub Actions (там есть GH_TOKEN), сбой не роняет синк."""
    if not os.environ.get("GH_TOKEN"):
        return
    try:
        found = json.loads(gh("issue", "list", "--state", "open", "--limit", "100", "--json", "number,title,body"))
        cur = next((i for i in found if i["title"] == ISSUE_TITLE), None)
        old = (cur["body"].partition(RENAMED_HEAD)[2] if cur else "").splitlines()
        rows = [l for l in old if l.startswith("- ")]
        for slug, k, name, new, fid in sorted(renamed):
            row = f"- `{slug}` · `{k}` · {name} → {new} · новый id `{fid}`"
            if row not in rows:
                rows.append(row)
        body = ""
        if lost:
            body += "Файлы пропали с диска, замену синк не нашёл. Поправьте ссылку в `_src/data.json` вручную.\n\n" + \
                "".join(f"- `{slug}` · `{k}` · старый id `{fid}`\n" for slug, k, fid in sorted(lost))
        if rows:
            body += ("\n" if body else "") + RENAMED_HEAD + "\n\n" + "\n".join(rows) + \
                "\n\nСтроки копятся; снимите их, закрыв issue.\n"
        if body and not cur:
            gh("issue", "create", "--title", ISSUE_TITLE, "--body", body)
        elif body and cur["body"].strip() != body.strip():
            gh("issue", "edit", str(cur["number"]), "--body", body)
        elif not body and cur:
            gh("issue", "close", str(cur["number"]), "--comment", "Пропавших файлов и замен по другому имени больше нет.")
    except Exception as exc:
        print(f"::warning::sync: issue о пропавших файлах не обновлена ({type(exc).__name__})")


def check_document(fid):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", fid):
        raise ValueError("invalid Drive ID")
    with urllib.request.urlopen(f"https://drive.google.com/file/d/{fid}/view", timeout=10) as response:
        if response.status != 200 or urllib.parse.urlsplit(response.url).hostname != "drive.google.com":
            raise ValueError("Drive sign-in required")
        if b"_DRIVE_VIEWER" not in response.read(65536):
            raise ValueError("Drive viewer unavailable")


def main():
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8")
        except Exception:
            pass
    url = os.environ.get("DRIVE_INDEX_URL", "").strip()
    key = os.environ.get("DRIVE_INDEX_KEY", "").strip()
    if not url or not key:
        return fail("DRIVE_INDEX_URL / DRIVE_INDEX_KEY не заданы")
    try:
        idx = fetch_index(url, key)
    except Exception as e:
        return fail(f"не удалось получить список с диска ({type(e).__name__})")
    if not isinstance(idx, dict):
        return fail("ответ списка — не JSON-объект")
    if idx.get("error"):
        return fail(f"сервер вернул ошибку: {repr(idx.get('error'))[:200]}")
    items = idx.get("items")
    if not isinstance(items, list):
        return fail("в ответе нет списка items")
    items = [c for c in items if isinstance(c, dict) and c.get("id")]
    if len(items) < MIN_ITEMS:
        return fail(f"в списке слишком мало файлов ({len(items)} < {MIN_ITEMS}), ничего не меняю")

    state = {}
    if STATE_PATH.exists():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    prev_n = state.get("items")
    if isinstance(prev_n, int) and len(items) < prev_n * MIN_RATIO:
        return fail(f"список сильно уменьшился ({prev_n} -> {len(items)}), ничего не меняю")

    by_id = {c["id"]: c for c in items}

    crlf = b"\r\n" in DATA_PATH.read_bytes()
    text = read_text(DATA_PATH)
    data = json.loads(text)
    paths = json.loads(PATHS_PATH.read_text(encoding="utf-8")) if PATHS_PATH.exists() else {}

    # все ссылки: (slug, k, lang|None, id)
    refs = []
    for pr in data["projects"]:
        for it in pr.get("items", []):
            v = it.get("id")
            if isinstance(v, dict):
                for lang, i in v.items():
                    refs.append((pr["slug"], it["k"], lang, i))
            elif isinstance(v, str):
                refs.append((pr["slug"], it["k"], None, v))

    checked = len(refs)
    used = {r[3] for r in refs}
    new_paths = dict(paths)
    missing = []       # (slug, k, id) — по первому упоминанию id
    seen = set()
    for slug, k, lang, fid in refs:
        if fid in seen:
            continue
        seen.add(fid)
        cur = by_id.get(fid)
        if cur:
            new_paths[fid] = rec_of(cur)
        else:
            missing.append((slug, k, fid))

    # защита от массовой пропажи (сбой диска или списка)
    limit = max(3, checked // 10)
    if len(missing) > limit:
        return fail(f"пропало {len(missing)} ссылок из {checked} (порог {limit}) — похоже на сбой, ничего не меняю")

    # поиск замен
    proposals = {}   # old -> candidate
    warn_lines = []
    lost = []        # (slug, k, id) без замены — для issue
    for slug, k, fid in missing:
        rec = paths.get(fid)
        cand = find_replacement(rec, items, used) if rec else None
        if cand:
            proposals[fid] = cand
        else:
            lost.append((slug, k, fid))
            warn_lines.append(f"::warning::{slug} {k}: файл {fid} пропал с диска, замену не нашёл")

    # два старых id не могут стать одним новым (например, en и ru)
    targets = {}
    for old, c in proposals.items():
        targets.setdefault(c["id"], []).append(old)
    mapping = {}
    where = {fid: (slug, k) for slug, k, fid in missing}
    for new, olds in targets.items():
        if len(olds) > 1:
            for old in olds:
                slug, k = where[old]
                lost.append((slug, k, old))
                warn_lines.append(f"::warning::{slug} {k}: файл {old} пропал с диска, замена {new} спорная (подходит нескольким ссылкам), не меняю")
        else:
            mapping[olds[0]] = proposals[olds[0]]

    if len(mapping) > MAX_REPLACED:
        return fail(f"замен за прогон {len(mapping)} > {MAX_REPLACED} — похоже на сбой, ничего не меняю")

    # Список виден владельцу Drive. Покупателю нужен доступ без авторизации.
    for old, candidate in mapping.items():
        slug, key = where[old]
        if data["labels"][key]["g"] == "docs":
            try:
                check_document(candidate["id"])
            except (OSError, ValueError) as exc:
                return fail(f"{slug} {key}: новый документ недоступен без входа ({type(exc).__name__})")

    # правка data.json
    new_text = text
    for old, c in mapping.items():
        new_text = new_text.replace(f'"{old}"', f'"{c["id"]}"')
    changed = new_text != text
    if changed:
        try:
            json.loads(new_text)
        except Exception:
            return fail("после замен data.json не разбирается, не записываю")
        for old, c in mapping.items():
            if f'"{old}"' in new_text or f'"{c["id"]}"' not in new_text:
                return fail(f"проверка замены {old} -> {c['id']} не прошла, не записываю")
        for old, c in mapping.items():
            new_paths[c["id"]] = rec_of(c)
            new_paths.pop(old, None)
        write_text(DATA_PATH, new_text.replace("\n", "\r\n") if crlf else new_text)

    for line in warn_lines:
        print(line)
    sync_issue(lost, renamed_rows(mapping, where, paths))

    write_text(PATHS_PATH, dump_json(new_paths))
    write_text(STATE_PATH, dump_json({"items": len(items)}))

    if changed:
        subprocess.run([sys.executable, str(ROOT / "build.py")], check=True, cwd=str(ROOT.parent))

    print(f"sync: проверено ссылок {checked}, заменено {len(mapping)}, предупреждений {len(warn_lines)}")
    for old, c in mapping.items():
        print(f"  {old} -> {c['id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
