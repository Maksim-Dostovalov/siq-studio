#!/usr/bin/env python3
"""SIQ Studio — редактор пакетов SIGame (.siq) для Linux.

Локальный сервер на 127.0.0.1 + интерфейс в браузере. Только стандартная библиотека Python;
для сжатия и выравнивания громкости используется ffmpeg, для диалогов выбора файла — kdialog.
Запуск: siqedit [файл.siq]
"""
import sys, os, json, zipfile, hashlib, shutil, tempfile, threading, time, secrets, subprocess
import urllib.parse, re, uuid, datetime, mimetypes, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
CATS = ("Images", "Audio", "Video", "Html")
LIMITS = {"Images": 1_000_000, "Audio": 5_000_000, "Video": 10_000_000}
NS = "https://github.com/VladimirKhil/SI/blob/master/assets/siq_5.xsd"
ZIP_SAFE = ";/?:@&=+$,#-_.!~*'()"
TOKEN = secrets.token_urlsafe(16)
LOCK = threading.RLock()
last_ping = time.monotonic()


def new_xml():
    today = datetime.date.today().strftime("%d.%m.%Y")
    return (f'<?xml version="1.0" encoding="utf-8"?><package name="Новый пакет" version="5" id="{uuid.uuid4()}" '
            f'date="{today}" difficulty="5" language="ru-RU" xmlns="{NS}"><info><authors><author></author></authors></info>'
            f'<rounds><round name="1"><themes><theme name="Тема 1"><questions>'
            f'<question price="100"><params><param name="question" type="content"><item></item></param></params>'
            f'<right><answer></answer></right></question></questions></theme></themes></round></rounds></package>')


class Package:
    def __init__(self):
        self.work = tempfile.mkdtemp(prefix="siqedit-", dir=os.path.expanduser("~/.cache"))
        self.counter = 0
        self.path = None
        self.xml = new_xml()
        self.media = {}    # (cat, name) -> {"file": path, "zipname": str|None}
        self.extra = {}    # zip name -> path (прочие файлы пакета сохраняются как есть)
        self.backed_up = set()
        self.hash_cache = {}

    def _slot(self, name):
        self.counter += 1
        ext = os.path.splitext(name)[1][:10]
        ext = ext if re.fullmatch(r"\.[A-Za-z0-9]+", ext or "") else ""
        return os.path.join(self.work, f"{self.counter:05d}{ext}")

    def reset(self):
        for d in (self.media, self.extra):
            for v in d.values():
                p = v["file"] if isinstance(v, dict) else v
                try: os.remove(p)
                except OSError: pass
        self.media, self.extra, self.path, self.xml = {}, {}, None, new_xml()

    def load(self, path):
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if "content.xml" not in names:
                raise ValueError("В архиве нет content.xml — это не пакет SIGame")
            xml = z.read("content.xml").decode("utf-8-sig")
            self.reset()
            self.xml = xml
            for info in z.infolist():
                n = info.filename
                if n == "content.xml" or n.endswith("/"):
                    continue
                dst = self._slot(n)
                with z.open(info) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                cat, _, rest = n.partition("/")
                if cat in CATS and rest and "/" not in rest:
                    self.media[(cat, urllib.parse.unquote(rest))] = {"file": dst, "zipname": n}
                else:
                    self.extra[n] = dst
        self.path = os.path.abspath(path)

    def sha(self, f):
        st = os.stat(f)
        key = (f, st.st_mtime_ns, st.st_size)
        if key not in self.hash_cache:
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            self.hash_cache[key] = h.hexdigest().upper()
        return self.hash_cache[key]

    def media_list(self):
        return [{"cat": c, "name": n, "size": os.path.getsize(m["file"])} for (c, n), m in sorted(self.media.items())]

    def state(self):
        return {"path": self.path, "xml": self.xml, "media": self.media_list(), "limits": LIMITS}

    def add_media(self, cat, name, stream, length):
        name = os.path.basename(name.replace("\\", "/")).strip() or "file"
        base, ext = os.path.splitext(name)
        i = 0
        while (cat, name) in self.media:
            i += 1
            name = f"{base}_{i}{ext}"
        dst = self._slot(name)
        with open(dst, "wb") as out:
            left = length
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk: break
                out.write(chunk); left -= len(chunk)
        self.media[(cat, name)] = {"file": dst, "zipname": None}
        return name

    def save(self, xml, path):
        esc = lambda s: s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
        if re.search(r"<files\b", xml):
            items = "".join(f'<file name="{esc(c + "/" + n)}" hash="{self.sha(m["file"])}" />'
                            for (c, n), m in sorted(self.media.items()))
            xml = re.sub(r"<files\b[^>]*?/>|<files\b[^>]*>.*?</files>", lambda _: f"<files>{items}</files>", xml, count=1, flags=re.S)
        if not xml.lstrip().startswith("<?xml"):
            xml = '<?xml version="1.0" encoding="utf-8"?>' + xml
        path = os.path.abspath(path)
        if os.path.exists(path) and path not in self.backed_up:
            shutil.copy2(path, path + ".bak")
        self.backed_up.add(path)
        tmp = path + ".tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            z.writestr("content.xml", b"\xef\xbb\xbf" + xml.encode("utf-8"))
            for (c, n), m in sorted(self.media.items()):
                zn = m["zipname"] or f"{c}/{urllib.parse.quote(n, safe=ZIP_SAFE)}"
                z.write(m["file"], zn, compress_type=zipfile.ZIP_STORED)
            for zn, f in self.extra.items():
                z.write(f, zn)
        os.replace(tmp, path)
        self.xml, self.path = xml, path
        return os.path.getsize(path)


PKG = Package()


def kdialog(*args):
    try:
        r = subprocess.run(["kdialog", *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    except FileNotFoundError:
        return None


def ffmpeg(args):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr.strip()[-300:])


def compress(cat, name):
    m = PKG.media[(cat, name)]
    src = m["file"]; ext = os.path.splitext(src)[1] or os.path.splitext(name)[1]
    out = src + ".new" + ext
    before = os.path.getsize(src)
    best = None
    try:
        if cat == "Video":
            for h, crf in ((480, 27), (480, 32), (360, 32), (360, 37), (240, 38)):
                ffmpeg(["-i", src, "-vf", f"scale=-2:'min({h},ih)',fps=fps='min(30,source_fps)'", "-c:v", "libx264",
                        "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                        "-ac", "2", "-movflags", "+faststart", "-f", "mp4", out])
                best = os.path.getsize(out)
                if best <= LIMITS["Video"]: break
        elif cat == "Images":
            for w in (1920, 1600, 1280, 1024, 800, 640, 480):
                extra = ["-q:v", "5"] if ext.lower() in (".jpg", ".jpeg") else []
                ffmpeg(["-i", src, "-vf", f"scale='min({w},iw)':-2", "-frames:v", "1", *extra, out])
                best = os.path.getsize(out)
                if best <= LIMITS["Images"]: break
        elif cat == "Audio":
            for br in ("128k", "96k", "64k", "48k"):
                ffmpeg(["-i", src, "-vn", "-b:a", br, out])
                best = os.path.getsize(out)
                if best <= LIMITS["Audio"]: break
        if best and best < before:
            os.replace(out, src)
        return {"before": before, "after": min(before, best or before)}
    finally:
        if os.path.exists(out): os.remove(out)


def probe(cat, name):
    f = PKG.media[(cat, name)]["file"]
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0:s=x", f], capture_output=True, text=True)
    m = re.match(r"(\d+)x(\d+)", r.stdout.strip())
    return {"width": int(m.group(1)), "height": int(m.group(2)), "size": os.path.getsize(f)} if m else {"width": 0, "height": 0, "size": os.path.getsize(f)}


def resize(cat, name, target, quality="normal"):
    """Уменьшает высоту видео или длинную сторону картинки до target пикселей. Файл заменяется всегда."""
    m = PKG.media[(cat, name)]
    src = m["file"]; ext = os.path.splitext(src)[1] or os.path.splitext(name)[1]
    out = src + ".new" + ext
    target = max(64, min(4320, int(target)))
    before = os.path.getsize(src)
    try:
        if cat == "Video":
            crf = {"high": "23", "normal": "27", "low": "32"}.get(quality, "27")
            ffmpeg(["-i", src, "-vf", f"scale=-2:'min({target},ih)'", "-c:v", "libx264", "-preset", "medium", "-crf", crf,
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4", out])
        elif cat == "Images":
            extra = ["-q:v", {"high": "2", "normal": "4", "low": "8"}.get(quality, "4")] if ext.lower() in (".jpg", ".jpeg") else []
            ffmpeg(["-i", src, "-vf", f"scale='if(gte(iw,ih),min({target},iw),-2)':'if(gte(iw,ih),-2,min({target},ih))'",
                    "-frames:v", "1", *extra, out])
        else:
            raise ValueError("разрешение меняется только у видео и изображений")
        os.replace(out, src)
        res = probe(cat, name); res["before"] = before
        return res
    finally:
        if os.path.exists(out): os.remove(out)


def cut(cat, name, start, end, suffix):
    """Вырезает фрагмент [start, end] секунд в новый файл пакета (с перекодированием, точно по кадру)."""
    if cat not in ("Video", "Audio"): raise ValueError("обрезать можно только видео и аудио")
    src = PKG.media[(cat, name)]["file"]
    base, ext = os.path.splitext(name)
    start = max(0.0, float(start)); dur = float(end) - start
    if dur < 0.1: raise ValueError("фрагмент короче 0,1 секунды")
    new = base + suffix + ext
    i = 1
    while (cat, new) in PKG.media:
        i += 1; new = f"{base}{suffix}_{i}{ext}"
    dst = PKG._slot(new)
    try:
        if cat == "Video":
            ffmpeg(["-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "23",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4", dst])
        else:
            ffmpeg(["-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}", "-vn", "-b:a", "160k", dst])
    except Exception:
        if os.path.exists(dst): os.remove(dst)
        raise
    PKG.media[(cat, new)] = {"file": dst, "zipname": None}
    return {"name": new, "size": os.path.getsize(dst)}


def normalize(cat, name):
    m = PKG.media[(cat, name)]
    src = m["file"]; ext = os.path.splitext(src)[1] or os.path.splitext(name)[1]
    out = src + ".new" + ext
    af = "loudnorm=I=-14:TP=-1.5:LRA=11"
    try:
        if cat == "Video":
            ffmpeg(["-i", src, "-c:v", "copy", "-af", af, "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", out])
        else:
            ffmpeg(["-i", src, "-vn", "-af", af, "-ar", "44100", "-b:a", "160k", out])
        os.replace(out, src)
        return {"size": os.path.getsize(src)}
    finally:
        if os.path.exists(out): os.remove(out)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a): pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        u = urllib.parse.urlsplit(self.path)
        parts = u.path.split("/", 2)
        if host not in ("127.0.0.1", "localhost") or len(parts) < 3 or not secrets.compare_digest(parts[1], TOKEN):
            self.send_json({"error": "forbidden"}, 403)
            return None, None
        return parts[2], urllib.parse.parse_qs(u.query)

    def do_GET(self):
        path, q = self.route()
        if path is None: return
        if path == "":
            with open(os.path.join(HERE, "index.html"), "rb") as f: body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body)
        elif path == "api/state":
            with LOCK: self.send_json(PKG.state())
        elif path.startswith("media/"):
            _, cat, name = (path.split("/", 2) + ["", ""])[:3]
            m = PKG.media.get((cat, urllib.parse.unquote(name)))
            if not m: return self.send_json({"error": "нет файла"}, 404)
            self.send_file(m["file"], urllib.parse.unquote(name))
        else:
            self.send_json({"error": "not found"}, 404)

    def send_file(self, f, name):
        size = os.path.getsize(f)
        start, end, code = 0, size - 1, 200
        rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                start = int(rng.group(1)); end = min(int(rng.group(2)), size - 1) if rng.group(2) else size - 1
            else:
                start = max(0, size - int(rng.group(2)))
            if start > end or start >= size:
                self.send_response(416); self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0"); self.end_headers(); return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206: self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(f, "rb") as fh:
                fh.seek(start); left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 18, left))
                    if not chunk: break
                    self.wfile.write(chunk); left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        global last_ping
        path, q = self.route()
        if path is None: return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            if path == "api/upload":
                cat = q.get("cat", [""])[0]
                if cat not in CATS: raise ValueError("неизвестная категория")
                with LOCK:
                    name = PKG.add_media(cat, q.get("name", ["file"])[0], self.rfile, length)
                    return self.send_json({"name": name, "media": PKG.media_list()})
            data = json.loads(self.rfile.read(length) or b"{}")
            if path == "api/ping":
                last_ping = time.monotonic()
                return self.send_json({"ok": True})
            with LOCK:
                if path == "api/save":
                    target = PKG.path
                    if data.get("saveAs") or not target:
                        start = target or os.path.expanduser("~/Документы/SIGame/" + (data.get("suggest") or "Новый пакет") + ".siq")
                        target = kdialog("--title", "Сохранить пакет", "--getsavefilename", start, "Пакеты SIGame (*.siq)")
                        if not target: return self.send_json({"cancelled": True})
                        if not target.lower().endswith(".siq"): target += ".siq"
                    size = PKG.save(data["xml"], target)
                    return self.send_json({"path": PKG.path, "size": size, "xml": PKG.xml})
                if path == "api/open":
                    p = data.get("path") or kdialog("--title", "Открыть пакет", "--getopenfilename",
                                                    os.path.dirname(PKG.path or os.path.expanduser("~/Документы/SIGame/x")),
                                                    "Пакеты SIGame (*.siq)")
                    if not p: return self.send_json({"cancelled": True})
                    PKG.load(p)
                    return self.send_json(PKG.state())
                if path == "api/new":
                    PKG.reset()
                    return self.send_json(PKG.state())
                if path == "api/delete-media":
                    for it in data["items"]:
                        m = PKG.media.pop((it["cat"], it["name"]), None)
                        if m:
                            try: os.remove(m["file"])
                            except OSError: pass
                    return self.send_json({"media": PKG.media_list()})
                if path == "api/cut":
                    key = (data["cat"], data["name"])
                    if key not in PKG.media: raise ValueError("нет такого файла")
                    res = cut(*key, data["start"], data["end"], data.get("suffix") or "-фрагмент")
                    res["media"] = PKG.media_list()
                    return self.send_json(res)
                if path in ("api/probe", "api/resize"):
                    key = (data["cat"], data["name"])
                    if key not in PKG.media: raise ValueError("нет такого файла")
                    res = probe(*key) if path == "api/probe" else resize(*key, data["target"], data.get("quality", "normal"))
                    res["media"] = PKG.media_list()
                    return self.send_json(res)
                if path in ("api/compress", "api/normalize"):
                    key = (data["cat"], data["name"])
                    if key not in PKG.media: raise ValueError("нет такого файла")
                    res = (compress if path == "api/compress" else normalize)(*key)
                    res["media"] = PKG.media_list()
                    return self.send_json(res)
            self.send_json({"error": "not found"}, 404)
        except Exception as e:  # ошибка показывается в интерфейсе
            self.send_json({"error": f"{e}"}, 500)


def watchdog(server):
    while True:
        time.sleep(15)
        if time.monotonic() - last_ping > 600:
            shutil.rmtree(PKG.work, ignore_errors=True)
            os._exit(0)


def main():
    global last_ping
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        try:
            PKG.load(args[0])
        except Exception as e:
            print(f"Не удалось открыть {args[0]}: {e}", file=sys.stderr)
            kdialog("--error", f"Не удалось открыть пакет:\n{e}")
            shutil.rmtree(PKG.work, ignore_errors=True)
            sys.exit(1)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/{TOKEN}/"
    print(url, flush=True)
    last_ping = time.monotonic()
    threading.Thread(target=watchdog, args=(server,), daemon=True).start()
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutil.rmtree(PKG.work, ignore_errors=True)


if __name__ == "__main__":
    main()
