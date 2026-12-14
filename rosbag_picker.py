#!/usr/bin/env python3
"""ros2 토픽 목록에서 골라 `ros2 bag record`를 실행하는 curses 도구 (표준 라이브러리만 사용).

사용: rosbag_picker.py [-n] [-- ros2 bag record 추가 옵션...]
  예) rosbag_picker.py -- -s mcap -d 600
  -n : 실행하지 않고 명령만 출력
  화면 안에서 ? 를 누르면 전체 키 목록이 나온다.
"""
import curses
import json
import locale
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import time

HIST_MAX = 30
MB, GB = 1 << 20, 1 << 30
CONF_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "rosbag_picker")
HIST_PATH = os.path.join(CONF_DIR, "history.json")
SET_PATH = os.path.join(CONF_DIR, "settings.json")
UTF8 = "utf" in (locale.getpreferredencoding(False) or "").lower()
G = ("│  ", "├─ ", "└─ ", "   ") if UTF8 else ("|  ", "|- ", "`- ", "   ")
STAR = "★" if UTF8 else "*"
CHECK = "[✓]" if UTF8 else "[x]"
HEAVY = {"sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage", "sensor_msgs/msg/PointCloud2"}
STATW = 19
HOT_BPS = 300 * 1024
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0x200000)

HELP = "Space sel  </> fold  / filter  s sel-only  T types  m measure  x opts  p pin  h hist  ? help  Enter rec"
HELP_LINES = [
    "Move        Up/Down j/k  PgUp/PgDn  g/G(top/bottom)  mouse wheel",
    "Select      Space : toggle row (group = all below)",
    "Mouse       click checkbox = select   click +/- marker = fold   wheel = scroll   (other clicks ignored)",
    "            a : all visible   n : none   T : select by message type",
    "Tree        <- / ->  fold / unfold   e / E  open / close all   t  tree <-> flat",
    "View        /  filter (Enter keep, Esc clear; / again clears an applied filter)   s  show selected only",
    "Measure     m  sample selected topics for 3s -> Hz and bytes/s (sum shown below)",
    "            colors: gray no data | white <1KB/s | yellow >=1KB/s | orange >=300KB/s | red >=1MB/s",
    "Record      o  output path/name   x  record options (storage, split, compression, cache)",
    "            Enter  confirm screen (o file name, d directory, shows free space) -> ros2 bag record",
    "History     h  history/presets (Enter load, p name/pin, d delete; deleting a preset asks y/N)",
    "            topics not available now are kept in the selection and listed in red at the bottom",
    "            p  pin: save current selection as a named preset (or [pin] button, top right)",
    "               if the selection already is a preset: rename, empty name = unpin",
    "Other       r  refresh topic list   q / Esc  quit",
    "",
    "Heavy = type Image/CompressedImage/PointCloud2, or measured >= 300KB/s: shown in red, marked '!'.",
]

OPTS = [
    ("storage", "storage (-s)", ["", "sqlite3", "mcap"], lambda v: ["-s", v]),
    ("split_dur", "split by time (-d)", [0, 60, 300, 600, 1800, 3600], lambda v: ["-d", str(v)]),
    ("split_size", "split by size (-b)", [0, 500 * MB, 1 * GB, 2 * GB, 4 * GB], lambda v: ["-b", str(v)]),
    ("compress", "compression", ["none", "file", "message"],
     lambda v: ["--compression-mode", v, "--compression-format", "zstd"]),
    ("cache", "max cache (--max-cache-size)", [0, 256 * MB, 512 * MB, 1 * GB, 2 * GB],
     lambda v: ["--max-cache-size", str(v)]),
    ("autoload", "load last record on start", [False, True], lambda v: []),
    ("tsname", "append timestamp to file name", [False, True], lambda v: []),
]
OPT_NOTE = {
    "tsname": "on: the folder becomes <name>_YYYY_MM_DD-HH_MM_SS, decided when recording starts (also toggle with t on the confirm page).",
    "autoload": "on: at startup, load the topics / out name / record options of the last started recording.",
    "compress": "file: whole file -> .zstd when closed (slow close, mcap/foxglove can't open directly). "
                "message: per-message, CPU load while recording.",
    "split_dur": "if both time and size are set, whichever is reached first splits the bag.",
}

PROBE = r"""
import sys, json, time, rclpy
from rclpy.qos import qos_profile_sensor_data
from rosidl_runtime_py.utilities import get_message
dur = float(sys.argv[1]); items = json.loads(sys.argv[2])
rclpy.init(); n = rclpy.create_node('rosbag_picker_probe')
st = {t: [0, 0] for t in items}
def mk(t):
    def cb(m):
        st[t][0] += 1; st[t][1] += len(m)
    return cb
subs = []
bad = []
for t, ty in items.items():
    try:
        subs.append(n.create_subscription(get_message(ty.split(',')[0].strip()), t, mk(t), qos_profile_sensor_data, raw=True))
    except Exception:
        bad.append(t)
end = time.time() + 1.0
while time.time() < end:
    rclpy.spin_once(n, timeout_sec=0.1)
for v in st.values():
    v[0] = v[1] = 0
end = time.time() + dur
while time.time() < end:
    rclpy.spin_once(n, timeout_sec=0.1)
print(json.dumps({'st': st, 'bad': bad}))
"""


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def save_settings(opts):
    conf = read_json(SET_PATH, {})
    conf["opts"] = opts
    write_json(SET_PATH, conf)


def save_last(topics, out, opts):
    conf = read_json(SET_PATH, {})
    conf["last"] = {"t": int(time.time()), "topics": sorted(topics), "out": out, "opts": rec_opts(opts)}
    write_json(SET_PATH, conf)


def rec_opts(opts):
    return {k: v for k, v in opts.items() if k != "autoload"}


def human(n):
    n = float(n)
    for u in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}GB"


def heavy(typ):
    return any(t.strip() in HEAVY for t in typ.split(","))


def valid(st):
    return bool(st) and st[0] >= 0


def stat_str(st):
    hz, bps = st
    if hz < 0:
        return "type n/a"
    return "no data" if hz == 0 else f"{hz:.1f}Hz {human(bps)}/s"


def stat_attr(st):
    hz, bps = st
    if hz < 0:
        return curses.color_pair(4)
    if hz == 0:
        return curses.A_DIM
    if bps >= MB:
        return curses.color_pair(4)
    if bps >= HOT_BPS:
        return curses.color_pair(6)
    if bps >= 1024:
        return curses.color_pair(5)
    return 0


def fmt_opt(key, v):
    if key in ("autoload", "tsname"):
        return "on" if v else "off"
    if key == "compress":
        return "off" if v == "none" else f"{v} (zstd)"
    if not v:
        return "(default)" if key in ("storage", "cache") else "off"
    if key == "split_dur":
        return f"{v}s"
    if key in ("split_size", "cache"):
        return human(v)
    return str(v)


def default_opts():
    return {k: vals[0] for k, _, vals, _ in OPTS}


def opt_args(opts):
    a = []
    for key, _, vals, fn in OPTS:
        v = opts.get(key, vals[0])
        if v and v != "none":
            a += fn(v)
    return a


def build_cmd(opts, extra, out, topics):
    return ["ros2", "bag", "record"] + opt_args(opts) + extra + (["-o", os.path.expanduser(out)] if out else []) + topics


def normalize(hist):
    pinned = sorted((e for e in hist if e.get("name")), key=lambda e: e["name"].lower())
    rest = sorted((e for e in hist if not e.get("name")), key=lambda e: -e["t"])
    return pinned + rest[:HIST_MAX]


def load_history():
    return normalize(read_json(HIST_PATH, []))


def save_history(hist):
    hist[:] = normalize(hist)
    write_json(HIST_PATH, hist)


def add_history(topics, out, extra, opts, name=None):
    key = sorted(topics)
    hist = load_history()
    old = next((e for e in hist if sorted(e["topics"]) == key), None)
    hist = [e for e in hist if e is not old]
    e = {"t": int(time.time()), "topics": key, "out": out, "extra": extra, "opts": rec_opts(opts)}
    nm = name or (old or {}).get("name")
    if nm:
        e["name"] = nm
    hist.append(e)
    save_history(hist)


def list_topics():
    out = subprocess.run(["ros2", "topic", "list", "-t"], capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "ros2 topic list failed")
    topics = []
    for line in out.stdout.splitlines():
        m = re.match(r"^(\S+)\s+\[(.*)\]\s*$", line)
        if m:
            topics.append((m.group(1), m.group(2)))
    return sorted(topics)


def measure(names, types, dur=3.0):
    items = {n: types[n] for n in names if n in types}
    r = subprocess.run([sys.executable, "-c", PROBE, str(dur), json.dumps(items)],
                       capture_output=True, text=True, timeout=dur + 30)
    if r.returncode != 0 or not r.stdout.strip():
        tail = (r.stderr.strip().splitlines() or ["probe failed"])[-1]
        raise RuntimeError(tail)
    raw = json.loads(r.stdout.strip().splitlines()[-1])
    bad = set(raw["bad"])
    res = {t: (c / dur, b / dur) for t, (c, b) in raw["st"].items() if t not in bad}
    res.update({t: (-1.0, 0.0) for t in bad})
    return res


def addn(stdscr, y, x, s, n, a=0):
    h, w = stdscr.getmaxyx()
    if 0 <= y < h and 0 <= x < w and n > 0:
        try:
            stdscr.addnstr(y, x, s, min(n, w - x), a)
        except curses.error:
            pass


def scroll(cur, top, body):
    if cur < top:
        top = cur
    if cur >= top + body:
        top = cur - body + 1
    return top


def prompt(stdscr, label, text=""):
    curses.curs_set(1)
    try:
        while True:
            h, w = stdscr.getmaxyx()
            addn(stdscr, h - 1, 0, (" " + label + text).ljust(w), w - 1, curses.A_REVERSE)
            try:
                stdscr.move(max(0, h - 1), max(0, min(w - 1, len(label) + 1 + len(text))))
            except curses.error:
                pass
            k = stdscr.getch()
            if k in (10, 13, curses.KEY_ENTER):
                return text
            if k == 27:
                return None
            if k in (curses.KEY_BACKSPACE, 127, 8):
                text = text[:-1]
            elif 32 <= k < 127:
                text += chr(k)
    finally:
        curses.curs_set(0)


def ask_yn(stdscr, text):
    h, w = stdscr.getmaxyx()
    addn(stdscr, h - 1, 0, (" " + text).ljust(w), w - 1, curses.A_REVERSE | curses.color_pair(4))
    stdscr.refresh()
    return stdscr.getch() in (ord("y"), ord("Y"))


def show_help(stdscr):
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    addn(stdscr, 0, 0, " keys  (any key to close)".ljust(w), w - 1, curses.A_REVERSE)
    for i, l in enumerate(HELP_LINES[:h - 2]):
        addn(stdscr, 2 + i, 1, l, w - 2)
    stdscr.refresh()
    stdscr.getch()


def opts_menu(stdscr, opts):
    cur = 0
    while True:
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        addn(stdscr, 0, 0, " record options  Up/Down move  Left/Right/Space change  Esc back".ljust(w), w - 1, curses.A_REVERSE)
        for i, (key, label, vals, _) in enumerate(OPTS):
            line = f" {label:<32} < {fmt_opt(key, opts.get(key, vals[0]))} >"
            addn(stdscr, 2 + i, 0, line.ljust(w - 1), w - 1, curses.A_REVERSE if i == cur else 0)
        note = OPT_NOTE.get(OPTS[cur][0], "")
        for j, l in enumerate(textwrap.wrap(note, max(20, w - 4))):
            addn(stdscr, 3 + len(OPTS) + j, 2, l, w - 3, curses.A_DIM)
        args = opt_args(opts)
        addn(stdscr, h - 2, 1, ("flags: " + (shlex.join(args) or "(none)")), w - 2)
        stdscr.refresh()
        k = stdscr.getch()
        key, _, vals, _ = OPTS[cur]
        if k in (27, ord("q"), ord("x")):
            save_settings(opts)
            return
        elif k in (curses.KEY_UP, ord("k")):
            cur = max(0, cur - 1)
        elif k in (curses.KEY_DOWN, ord("j")):
            cur = min(len(OPTS) - 1, cur + 1)
        elif k in (curses.KEY_RIGHT, ord(" "), 10, 13, ord("l")):
            i = vals.index(opts.get(key, vals[0])) if opts.get(key, vals[0]) in vals else 0
            opts[key] = vals[(i + 1) % len(vals)]
        elif k == curses.KEY_LEFT:
            i = vals.index(opts.get(key, vals[0])) if opts.get(key, vals[0]) in vals else 0
            opts[key] = vals[(i - 1) % len(vals)]


def pick_type(stdscr, topics, sel):
    bytype = {}
    for n, t in topics:
        bytype.setdefault(t, []).append(n)
    keys = sorted(bytype, key=lambda t: (not heavy(t), t))
    cur = top = 0
    while True:
        h, w = stdscr.getmaxyx()
        body = max(1, h - 2)
        cur = max(0, min(cur, len(keys) - 1))
        top = scroll(cur, top, body)
        stdscr.erase()
        addn(stdscr, 0, 0, " by message type  Space/Enter toggle all of that type  Esc back".ljust(w), w - 1, curses.A_REVERSE)
        for i, t in enumerate(keys[top:top + body]):
            names = bytype[t]
            n = sum(1 for x in names if x in sel)
            mark = CHECK if n == len(names) else "[-]" if n else "[ ]"
            attr = curses.A_REVERSE if top + i == cur else 0
            if n:
                attr |= curses.color_pair(1) | curses.A_BOLD
            elif heavy(t) and top + i != cur:
                attr |= curses.color_pair(4)
            line = f" {mark} {t}  ({n}/{len(names)})" + ("  !" if heavy(t) else "")
            addn(stdscr, 1 + i, 0, line.ljust(w - 1), w - 1, attr)
        stdscr.refresh()
        k = stdscr.getch()
        if k in (27, ord("q"), ord("T")):
            return
        elif k in (curses.KEY_UP, ord("k")):
            cur -= 1
        elif k in (curses.KEY_DOWN, ord("j")):
            cur += 1
        elif k in (ord(" "), 10, 13, curses.KEY_ENTER) and keys:
            names = set(bytype[keys[cur]])
            if names <= sel:
                sel.difference_update(names)
            else:
                sel.update(names)


def pick_history(stdscr, hist, available):
    cur = top = 0
    while True:
        h, w = stdscr.getmaxyx()
        body = max(1, h - 2)
        cur = max(0, min(cur, len(hist) - 1))
        top = scroll(cur, top, body)
        stdscr.erase()
        addn(stdscr, 0, 0, " history  Enter load  p name/pin  d delete  Esc back".ljust(w), w - 1, curses.A_REVERSE)
        if not hist:
            addn(stdscr, 2, 2, "(empty)", w - 3)
        for i, e in enumerate(hist[top:top + body]):
            miss = sum(1 for t in e["topics"] if t not in available)
            head = f" {STAR} {e['name']}  " if e.get("name") else " "
            head += f"{time.strftime('%m-%d %H:%M', time.localtime(e['t']))}  {len(e['topics']):>2} topics"
            if miss:
                head += f" ({miss} missing)"
            if e.get("out"):
                head += f"  out:{e['out']}"
            line = head + "  " + " ".join(e["topics"])
            attr = curses.A_REVERSE if top + i == cur else 0
            if e.get("name"):
                attr |= curses.A_BOLD
            addn(stdscr, 1 + i, 0, line.ljust(w - 1), w - 1, attr)
            if e.get("name"):
                addn(stdscr, 1 + i, 1, f"{STAR} {e['name']}", max(0, w - 2), attr | curses.color_pair(3))
        stdscr.refresh()
        k = stdscr.getch()
        if k in (27, ord("q"), ord("h")):
            return None
        elif k in (curses.KEY_UP, ord("k")):
            cur -= 1
        elif k in (curses.KEY_DOWN, ord("j")):
            cur += 1
        elif k in (10, 13, curses.KEY_ENTER) and hist:
            return hist[cur]
        elif k == ord("d") and hist:
            e = hist[cur]
            if not e.get("name") or ask_yn(stdscr, f"delete preset '{e['name']}'? [y/N] "):
                del hist[cur]
                save_history(hist)
        elif k == ord("p") and hist:
            e = hist[cur]
            name = prompt(stdscr, "name (empty = unpin): ", e.get("name", ""))
            if name is not None:
                if name.strip():
                    e["name"] = name.strip()
                else:
                    e.pop("name", None)
                save_history(hist)
                cur = next((i for i, x in enumerate(hist) if x is e), 0)


def auto_name():
    return time.strftime("rosbag2_%Y_%m_%d-%H_%M_%S")


def compose_out(d, n):
    d, n = d.strip(), n.strip()
    if not d and not n:
        return ""
    return os.path.join(d, n) if d else n


def final_out(out, stamp_opt, stamp):
    if not out:
        return ""
    if out.endswith(os.sep):
        return out + "rosbag2_" + stamp
    return out + "_" + stamp if stamp_opt else out


def target_info(out):
    path = os.path.abspath(os.path.expanduser(out or auto_name()))
    anc = path
    while not os.path.exists(anc) and os.path.dirname(anc) != anc:
        anc = os.path.dirname(anc)
    try:
        free = shutil.disk_usage(anc).free
    except OSError:
        free = None
    return path, os.path.exists(path), free


def confirm(stdscr, mkcmd, topics, isheavy, stats, missing, out, opts):
    warn = ""
    while True:
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        dirp, name = os.path.split(out)
        stamp = time.strftime("%Y_%m_%d-%H_%M_%S")
        final = final_out(out, opts.get("tsname"), stamp)
        cmd = mkcmd(final)
        path, exists, free = target_info(final)
        nh = sum(1 for t in topics if isheavy(t))
        addn(stdscr, 0, 0, f" record {len(topics)} topics?" + (f"  (heavy: {nh})" if nh else "") + (f"  ({len(missing)} not available now)" if missing else ""), w - 1, curses.A_REVERSE)
        addn(stdscr, 2, 2, "save to: " + path, w - 3, curses.A_BOLD | (curses.color_pair(4) if exists else 0))
        addn(stdscr, 3, 2, f"  directory: {dirp or '(current)'}    file name: {name or '(auto timestamp)'}    timestamp suffix: {'on' if opts.get('tsname') else 'off'}", w - 3)
        meas = [stats[t] for t in topics if valid(stats.get(t))]
        badt = [t for t in topics if stats.get(t) and stats[t][0] < 0]
        tot = sum(b for _, b in meas)
        fl = "free space: " + (human(free) if free is not None else "unknown")
        if free is not None and tot > 0 and len(meas) == len(topics):
            fl += f"  (~ {free / tot / 3600:.1f} h at the measured rate)"
        addn(stdscr, 4, 2, fl, w - 3, curses.A_DIM)
        if exists:
            addn(stdscr, 5, 2, "already exists - ros2 bag refuses to overwrite; change the name or directory", w - 3, curses.color_pair(4))
        if badt:
            addn(stdscr, 6, 2, f"{len(badt)} topic(s) have message types this PC cannot load: the recorder will stop with an error", w - 3, curses.color_pair(4) | curses.A_BOLD)
        y = 7
        for l in textwrap.wrap(shlex.join(cmd), max(20, w - 4), break_long_words=True, break_on_hyphens=False)[:max(1, h // 4)]:
            addn(stdscr, y, 2, l, w - 3, curses.A_BOLD)
            y += 1
        y += 1
        if meas:
            addn(stdscr, y, 2, f"measured {len(meas)}/{len(topics)}:  {human(tot)}/s  ~ {human(tot * 3600)}/hour"
                           + ("" if len(meas) == len(topics) else "  (partial)"), w - 3)
        else:
            addn(stdscr, y, 2, "no bandwidth measured (press m on the main screen)", w - 3, curses.A_DIM)
        y += 2
        room = h - y - 2
        for t in topics[:max(0, room)]:
            hv = isheavy(t)
            st = stats.get(t)
            line = f" {'!' if hv else ' '} {t}" + ("   not available now" if t in missing else "")
            addn(stdscr, y, 0, line, w - 1, curses.color_pair(4) if hv or t in missing else 0)
            if st and len(line) + 3 < w - 1:
                addn(stdscr, y, len(line) + 3, stat_str(st), w - 2 - len(line) - 3, stat_attr(st))
            y += 1
        if len(topics) > max(0, room):
            addn(stdscr, y, 2, f"... +{len(topics) - max(0, room)} more", w - 3, curses.A_DIM)
        foot = warn or " Enter/y record    o file name    d directory    t timestamp suffix    n/Esc back"
        addn(stdscr, h - 1, 0, foot.ljust(w), w - 1, curses.A_REVERSE)
        stdscr.refresh()
        warn = ""
        k = stdscr.getch()
        if k in (10, 13, curses.KEY_ENTER, ord("y")):
            if exists:
                warn = " target already exists - change the name (o) or directory (d) first"
                continue
            return True, out, final
        if k in (27, ord("n"), ord("q")):
            return False, out, final
        if k == ord("t"):
            opts["tsname"] = not opts.get("tsname")
            save_settings(opts)
        if k == ord("o"):
            v = prompt(stdscr, "file name (empty = auto): ", name)
            if v is not None:
                out = compose_out(dirp, v)
        elif k == ord("d"):
            v = prompt(stdscr, "directory (empty = current, ~ ok): ", dirp)
            if v is not None:
                out = compose_out(v, name)


def build_rows(vis, expanded, force):
    root = {}
    for name, typ in vis:
        node = {"c": root, "t": None}
        for part in name.strip("/").split("/"):
            node = node["c"].setdefault(part, {"c": {}, "t": None})
            node.setdefault("c", {})
        node["t"] = (name, typ)

    def leaves(n):
        out = [n["t"][0]] if n["t"] else []
        for c in n["c"].values():
            out += leaves(c)
        return out

    rows, groups = [], []

    def guide(anc, last):
        if not anc:
            return ""
        return "".join(G[0] if a else G[3] for a in anc[1:]) + (G[2] if last else G[1])

    def walk(children, depth, prefix, anc):
        keys = sorted(children)
        for i, key in enumerate(keys):
            last = i == len(keys) - 1
            node, label, path = children[key], key, prefix + "/" + key
            while node["t"] is None and len(node["c"]) == 1:
                k2, node = next(iter(node["c"].items()))
                label, path = label + "/" + k2, path + "/" + k2
            if not node["c"]:
                rows.append({"kind": "topic", "label": label, "depth": depth, "pre": guide(anc, last), "leaves": [node["t"][0]], "type": node["t"][1]})
                continue
            groups.append(path)
            lv = leaves(node)
            is_open = force or path in expanded
            rows.append({"kind": "group", "label": label, "depth": depth, "pre": guide(anc, last), "leaves": lv, "path": path, "open": is_open})
            if is_open:
                if node["t"]:
                    rows.append({"kind": "topic", "label": "(self)", "depth": depth + 1, "pre": guide(anc + [not last], False), "leaves": [node["t"][0]], "type": node["t"][1]})
                walk(node["c"], depth + 1, path, anc + [not last])

    walk(root, 0, "", [])
    return rows, groups


def flat_rows(vis):
    return [{"kind": "topic", "label": n, "depth": 0, "pre": "", "leaves": [n], "type": t} for n, t in vis]


def tui(stdscr, state):
    curses.curs_set(0)
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN, -1)
    curses.init_pair(2, curses.COLOR_CYAN, -1)
    curses.init_pair(3, curses.COLOR_YELLOW, -1)
    curses.init_pair(4, curses.COLOR_RED, -1)
    curses.init_pair(5, curses.COLOR_YELLOW, -1)
    curses.init_pair(6, 208 if curses.COLORS >= 256 else curses.COLOR_YELLOW, -1)
    curses.mouseinterval(0)
    curses.mousemask(curses.BUTTON1_PRESSED | curses.BUTTON4_PRESSED | WHEEL_DOWN)
    stdscr.keypad(True)

    topics, sel, opts, extra = state["topics"], state["sel"], state["opts"], state["extra"]
    hist = load_history()
    flt, out, cur, top, msg, mode = "", state["out"], 0, 0, "", None
    tree, only_sel, stats = True, False, {}
    expanded = set(build_rows(topics, set(), True)[1])

    def reveal(names):
        for n in names:
            parts = n.strip("/").split("/")
            for i in range(1, len(parts)):
                expanded.add("/" + "/".join(parts[:i]))

    def hot(name):
        st = stats.get(name)
        return bool(st) and st[1] >= HOT_BPS

    def is_heavy(name):
        return heavy(types.get(name, "")) or hot(name)

    def pinned_entry():
        key = sorted(sel)
        return next((e for e in hist if e.get("name") and sorted(e["topics"]) == key), None)

    def do_pin():
        if not sel:
            return "select topics first"
        old = pinned_entry()
        name = prompt(stdscr, "preset name (empty = unpin): " if old else "preset name: ", old["name"] if old else "")
        if name is None:
            return ""
        name = name.strip()
        if name:
            add_history(sorted(sel), out, extra, opts, name)
            hist[:] = load_history()
            return f"pinned '{name}' ({len(sel)} topics)"
        if old:
            old.pop("name", None)
            save_history(hist)
            return "unpinned"
        return ""

    if opts.get("autoload"):
        last = read_json(SET_PATH, {}).get("last") or max(load_history(), key=lambda e: e["t"], default=None)
        if last:
            sel.update(last["topics"])
            reveal(sel)
            out = last.get("out", "")
            opts.update(rec_opts(last.get("opts", {})))
            miss = sum(1 for t in sel if t not in {n for n, _ in topics})
            msg = f"loaded last record: {len(sel)} topics" + (f" ({miss} not available now)" if miss else "")
        else:
            msg = "autoload on, but no previous record yet"

    def toggle(r):
        lv = set(r["leaves"])
        if lv <= sel:
            sel.difference_update(lv)
        else:
            sel.update(lv)

    while True:
        types = dict(topics)
        vis = [t for t in topics if flt.lower() in t[0].lower() and (not only_sel or t[0] in sel)]
        force = bool(flt) or only_sel
        if tree:
            rows, groups = build_rows(vis, expanded, force)
        else:
            rows, groups = flat_rows(vis), []
        miss_rows = sorted(n for n in sel if n not in types and flt.lower() in n.lower())
        if miss_rows:
            rows = rows + [{"kind": "sep", "label": "", "depth": 0, "pre": "", "leaves": []}] + [
                {"kind": "topic", "label": n, "depth": 0, "pre": "", "leaves": [n], "type": "not available now", "missing": True}
                for n in miss_rows]
        cur = max(0, min(cur, len(rows) - 1))
        h, w = stdscr.getmaxyx()
        body = max(1, h - 3)
        top = scroll(cur, top, body)

        lefts = []
        for r in rows:
            if r["kind"] == "sep":
                lefts.append((" --- not available now (kept in selection, recorded when they appear) ---", 0))
                continue
            lv = r["leaves"]
            n = sum(1 for l in lv if l in sel)
            mark = CHECK if n == len(lv) else "[-]" if n else "[ ]"
            if r["kind"] == "group":
                s = f" {mark} {r['pre']}{'-' if r['open'] else '+'} {r['label']}/ ({n}/{len(lv)})"
                nh = sum(1 for l in lv if is_heavy(l))
                if nh:
                    s += f" !{nh}"
            else:
                s = f" {mark} {r['pre']}{r['label']}"
            lefts.append((s, n))
        tl = [len(s) for (s, _), r in zip(lefts, rows) if r["kind"] == "topic" and not r.get("missing")]
        statw = STATW if stats else 0
        typecol = min(max(tl) + 2, w * 2 // 3) if tl else 0

        stdscr.erase()
        head = f" ros2 bag topics  selected {len(sel)} / {len(topics)}  [{'tree' if tree else 'flat'}]"
        if only_sel:
            head += " [selected only]"
        if flt or mode == "filter":
            head += f"  filter:{flt}" + ("_" if mode == "filter" else "")
        head += f"  out:{out or '(auto)'}" + ("_" if mode == "output" else "")
        pe = pinned_entry() if sel else None
        if pe:
            head += f"  {STAR} {pe['name']}"
        addn(stdscr, 0, 0, head.ljust(w), w - 1, curses.A_REVERSE)
        btn = " [pinned] " if pe else " [pin] "
        addn(stdscr, 0, max(0, w - 1 - len(btn)), btn, len(btn), curses.A_REVERSE | curses.A_BOLD | curses.color_pair(3))

        if not rows:
            addn(stdscr, 2, 2, "(no topics)", w - 3)
        for i, r in enumerate(rows[top:top + body]):
            y, idx = 1 + i, top + i
            s, n = lefts[idx]
            attr = curses.A_REVERSE if idx == cur else 0
            if r["kind"] == "sep" or r.get("missing"):
                txt = s if r["kind"] == "sep" else s + "   not available now"
                addn(stdscr, y, 0, txt.ljust(w - 1), w - 1, attr | curses.color_pair(4) | curses.A_BOLD)
                continue
            if n:
                attr |= curses.color_pair(1) | curses.A_BOLD
            if r["kind"] == "group":
                if idx != cur and not n:
                    attr |= curses.color_pair(3)
                addn(stdscr, y, 0, s.ljust(w - 1), w - 1, attr)
                continue
            typ = r["type"]
            room = w - 1 - typecol - statw
            tdisp = typ if len(typ) <= room else (typ[-room:] if room > 3 else "")
            addn(stdscr, y, 0, (s[:typecol - 1].ljust(typecol) + tdisp).ljust(w - 1), w - 1, attr)
            nm = r["leaves"][0]
            st = stats.get(nm)
            if tdisp and idx != cur:
                if not st:
                    tattr = 0
                elif st[0] < 0:
                    tattr = curses.color_pair(4)
                elif hot(nm):
                    tattr = stat_attr(st)
                else:
                    tattr = curses.color_pair(2)
                addn(stdscr, y, typecol, tdisp, len(tdisp), tattr)
            if st and statw:
                txt = stat_str(st).rjust(statw - 1)
                addn(stdscr, y, w - statw, txt, statw - 1, stat_attr(st) | (curses.A_REVERSE if idx == cur else 0))

        hs = sum(1 for t in sel if is_heavy(t))
        ms = [stats[t] for t in sel if valid(stats.get(t))]
        nbad = sum(1 for t in sel if stats.get(t) and stats[t][0] < 0)
        summ = f" sel {len(sel)}" + (f" heavy {hs}" if hs else "") + (f" type-n/a {nbad}" if nbad else "")
        if ms:
            summ += f" | {human(sum(b for _, b in ms))}/s ({len(ms)}/{len(sel)} measured)"
        info = ""
        if rows:
            r = rows[cur]
            if r["kind"] == "topic":
                info = f"{r['leaves'][0]} [{r['type']}]"
            elif r["kind"] == "group":
                gm = [stats[l] for l in r["leaves"] if valid(stats.get(l))]
                info = f"{r['path']}/ : {lefts[cur][1]} of {len(r['leaves'])} selected"
                if gm:
                    info += f"  {human(sum(b for _, b in gm))}/s"
        addn(stdscr, h - 2, 0, (summ + "  |  " + info).ljust(w), w - 1, curses.A_DIM)
        foot = msg or HELP
        addn(stdscr, h - 1, 0, foot.ljust(w), w - 1, curses.A_BOLD if msg else curses.A_DIM)
        stdscr.refresh()
        msg = ""

        k = stdscr.getch()
        if mode:
            if k in (10, 13, curses.KEY_ENTER):
                mode = None
            elif k == 27:
                if mode == "filter":
                    flt = ""
                mode = None
            elif k in (curses.KEY_BACKSPACE, 127, 8):
                if mode == "filter":
                    flt = flt[:-1]
                else:
                    out = out[:-1]
            elif 32 <= k < 127:
                if mode == "filter":
                    flt += chr(k)
                else:
                    out += chr(k)
            continue

        if k in (ord("q"), 27):
            return None
        elif k in (curses.KEY_UP, ord("k")):
            cur -= 1
        elif k in (curses.KEY_DOWN, ord("j")):
            cur += 1
        elif k == curses.KEY_PPAGE:
            cur -= body
        elif k == curses.KEY_NPAGE:
            cur += body
        elif k in (curses.KEY_HOME, ord("g")):
            cur = 0
        elif k in (curses.KEY_END, ord("G")):
            cur = len(rows) - 1
        elif k == ord(" ") and rows:
            toggle(rows[cur])
        elif k in (curses.KEY_RIGHT, ord("l")) and rows and rows[cur]["kind"] == "group":
            expanded.add(rows[cur]["path"])
        elif k == curses.KEY_LEFT and rows:
            r = rows[cur]
            if r["kind"] == "group" and r["open"] and not force:
                expanded.discard(r["path"])
            else:
                j = cur
                while j > 0 and rows[j]["depth"] >= r["depth"]:
                    j -= 1
                cur = j
        elif k == ord("e"):
            expanded.update(groups)
        elif k == ord("E"):
            expanded.clear()
            top = 0
        elif k == ord("t"):
            tree = not tree
            cur = top = 0
        elif k == ord("s"):
            only_sel = not only_sel
            cur = top = 0
        elif k == ord("a"):
            names = {t[0] for t in vis}
            if names <= sel:
                sel -= names
            else:
                sel |= names
        elif k == ord("n"):
            sel.clear()
        elif k == ord("T"):
            pick_type(stdscr, topics, sel)
        elif k == ord("x"):
            opts_menu(stdscr, opts)
        elif k == ord("?"):
            show_help(stdscr)
        elif k == ord("m"):
            if not sel:
                msg = "select topics first (m measures the selected ones)"
            else:
                addn(stdscr, h - 1, 0, f" measuring {len(sel)} topics for 3s ...".ljust(w), w - 1, curses.A_REVERSE)
                stdscr.refresh()
                try:
                    stats.update(measure(sorted(sel), types))
                    msg = f"measured {len(sel)} topics"
                except Exception as e:
                    msg = f"measure failed: {e}"
        elif k == ord("/"):
            if flt:
                flt = ""
                cur = top = 0
                msg = "filter cleared"
            else:
                mode = "filter"
        elif k == ord("o"):
            mode = "output"
        elif k in (ord("p"), ord("P")):
            msg = do_pin()
        elif k == ord("h"):
            e = pick_history(stdscr, hist, {t[0] for t in topics})
            if e:
                names = {t[0] for t in topics}
                sel.clear()
                sel.update(e["topics"])
                reveal(sel)
                out = e.get("out", "")
                if e.get("opts"):
                    opts.update(rec_opts(e["opts"]))
                    save_settings(opts)
                miss = sum(1 for t in sel if t not in names)
                msg = f"loaded {len(sel)} topics" + (f" ({miss} not available now, red at bottom)" if miss else "")
        elif k == ord("r"):
            try:
                topics[:] = list_topics()
                expanded.update(build_rows(topics, set(), True)[1])
                msg = f"refreshed: {len(topics)} topics"
            except Exception as e:
                msg = f"refresh failed: {e}"
        elif k in (10, 13, curses.KEY_ENTER):
            if not sel:
                msg = "no topics selected"
            else:
                chosen = sorted(sel)
                ok, out, final = confirm(stdscr, lambda o: build_cmd(opts, extra, o, chosen), chosen, is_heavy, stats,
                                         {t for t in chosen if t not in types}, out, opts)
                if ok:
                    state["out"], state["final"] = out, final
                    return chosen
        elif k == curses.KEY_MOUSE:
            try:
                _, mx, my, _, bstate = curses.getmouse()
            except curses.error:
                continue
            if bstate & curses.BUTTON4_PRESSED:
                cur -= 3
            elif bstate & WHEEL_DOWN:
                cur += 3
            elif bstate & curses.BUTTON1_PRESSED and my == 0 and mx >= w - 11:
                msg = do_pin()
            elif bstate & curses.BUTTON1_PRESSED and 1 <= my <= body:
                idx = top + my - 1
                if idx < len(rows):
                    r = rows[idx]
                    fx = 5 + len(r["pre"])
                    if mx <= 4:
                        cur = idx
                        toggle(r)
                    elif r["kind"] == "group" and fx <= mx <= fx + 1:
                        cur = idx
                        if force:
                            msg = "fold disabled while filter / selected-only is on"
                        elif r["open"]:
                            expanded.discard(r["path"])
                        else:
                            expanded.add(r["path"])


def main():
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    dry = "-n" in argv or "--print" in argv
    if any(a in ("-h", "--help") for a in argv):
        print(__doc__)
        return

    if not shutil.which("ros2"):
        sys.exit("ros2 not found. source /opt/ros/<distro>/setup.bash first.")
    try:
        topics = list_topics()
    except Exception as e:
        sys.exit(f"cannot list topics: {e}")

    opts = default_opts()
    opts.update(read_json(SET_PATH, {}).get("opts", {}))
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    state = {"topics": topics, "sel": set(), "out": "", "opts": opts, "extra": extra}
    chosen = curses.wrapper(tui, state)
    if not chosen:
        return

    cmd = build_cmd(opts, extra, state.get("final", state["out"]), chosen)
    add_history(chosen, state["out"], extra, opts)
    save_last(chosen, state["out"], opts)
    print(shlex.join(cmd))
    if not dry:
        os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
