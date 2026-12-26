#!/usr/bin/env python3
"""SIQ Studio — редактор пакетов SIGame (.siq) для Linux и Windows.

Локальный сервер на 127.0.0.1 + интерфейс в браузере. Только стандартная библиотека Python;
для обработки видео, звука и картинок нужен ffmpeg. Диалоги выбора файла: системный в Windows, kdialog, zenity или tkinter в Linux.
Запуск: python siqedit.py [файл.siq] [--no-browser]
"""
import sys, os, json, zipfile, hashlib, shutil, tempfile, threading, time, secrets, signal, subprocess
import urllib.parse, re, uuid, datetime, mimetypes, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
CATS = ("Images", "Audio", "Video", "Html")
LIMITS = {"Images": 1_000_000, "Audio": 5_000_000, "Video": 10_000_000}
NS = "https://github.com/VladimirKhil/SI/blob/master/assets/siq_5.xsd"
ZIP_SAFE = ";/?:@&=+$,#-_.!~*'()"
TOKEN = secrets.token_urlsafe(16)
LOCK = threading.RLock()
WINDOWS = os.name == "nt"
# не полагаемся на системную таблицу типов: в Windows она берётся из реестра и бывает неполной
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
        ".avif": "image/avif", ".bmp": "image/bmp", ".svg": "image/svg+xml", ".mp3": "audio/mpeg", ".ogg": "audio/ogg",
        ".opus": "audio/ogg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
        ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
        ".html": "text/html", ".htm": "text/html"}
pinged = threading.Event()


def work_root():
    """Каталог для распакованных медиафайлов. В Linux это ~/.cache, потому что /tmp часто лежит в памяти."""
    if WINDOWS:
        return tempfile.gettempdir()
    d = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    os.makedirs(d, exist_ok=True)
    return d


def new_xml():
    today = datetime.date.today().strftime("%d.%m.%Y")
    return (f'<?xml version="1.0" encoding="utf-8"?><package name="Новый пакет" version="5" id="{uuid.uuid4()}" '
            f'date="{today}" difficulty="5" language="ru-RU" xmlns="{NS}"><info><authors><author></author></authors></info>'
            f'<rounds><round name="1"><themes><theme name="Тема 1"><questions>'
            f'<question price="100"><params><param name="question" type="content"><item></item></param></params>'
            f'<right><answer></answer></right></question></questions></theme></themes></round></rounds></package>')


class Package:
    def __init__(self):
        self.work = tempfile.mkdtemp(prefix="siqedit-", dir=work_root())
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

    def replace_file(self, m, new):
        """Подменяет файл новым. Старый удаляется, если его не держит открытым браузер (в Windows это мешает удалению)."""
        old, m["file"] = m["file"], new
        try: os.remove(old)
        except OSError: pass   # уйдёт вместе с рабочим каталогом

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
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                z.writestr("content.xml", b"\xef\xbb\xbf" + xml.encode("utf-8"))
                for (c, n), m in sorted(self.media.items()):
                    zn = m["zipname"] or f"{c}/{urllib.parse.quote(n, safe=ZIP_SAFE)}"
                    z.write(m["file"], zn, compress_type=zipfile.ZIP_STORED)
                for zn, f in self.extra.items():
                    z.write(f, zn)
            os.replace(tmp, path)
        except BaseException:
            try: os.remove(tmp)
            except OSError: pass
            raise
        self.xml, self.path = xml, path
        return os.path.getsize(path)


PKG = Package()


def run(cmd):
    """Запуск внешней программы без мелькающего окна консоли в Windows."""
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def documents_dir():
    d = None
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                d = os.path.expandvars(winreg.QueryValueEx(k, "Personal")[0])
        except OSError:
            d = os.path.expanduser("~/Documents")
    elif shutil.which("xdg-user-dir"):
        d = run(["xdg-user-dir", "DOCUMENTS"]).stdout.strip()
    d = d if d and os.path.isdir(d) else os.path.expanduser("~")
    sub = os.path.join(d, "SIGame")
    return sub if os.path.isdir(sub) else d


TK_DIALOG = """
import sys, tkinter
from tkinter import filedialog
mode, title, folder, name = sys.argv[1:5]
root = tkinter.Tk(); root.withdraw(); root.attributes("-topmost", True); root.update()
opts = dict(parent=root, title=title, initialdir=folder, filetypes=[("SIGame", "*.siq")])
if mode == "save":
    path = filedialog.asksaveasfilename(initialfile=name, defaultextension=".siq", **opts)
else:
    path = filedialog.askopenfilename(**opts)
sys.stdout.write(path or "")
"""


def win_ask_file(save, title, folder, name):
    """Стандартное окно Windows через comdlg32, без tkinter."""
    import ctypes
    from ctypes import wintypes as w

    class OPENFILENAME(ctypes.Structure):
        _fields_ = [("lStructSize", w.DWORD), ("hwndOwner", w.HWND), ("hInstance", w.HINSTANCE), ("lpstrFilter", w.LPCWSTR),
                    ("lpstrCustomFilter", w.LPWSTR), ("nMaxCustFilter", w.DWORD), ("nFilterIndex", w.DWORD), ("lpstrFile", w.LPWSTR),
                    ("nMaxFile", w.DWORD), ("lpstrFileTitle", w.LPWSTR), ("nMaxFileTitle", w.DWORD), ("lpstrInitialDir", w.LPCWSTR),
                    ("lpstrTitle", w.LPCWSTR), ("Flags", w.DWORD), ("nFileOffset", w.WORD), ("nFileExtension", w.WORD),
                    ("lpstrDefExt", w.LPCWSTR), ("lCustData", w.LPARAM), ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", w.LPCWSTR),
                    ("pvReserved", ctypes.c_void_p), ("dwReserved", w.DWORD), ("FlagsEx", w.DWORD)]

    user32, comdlg32, ole32 = ctypes.WinDLL("user32"), ctypes.WinDLL("comdlg32"), ctypes.WinDLL("ole32")
    user32.CreateWindowExW.restype = w.HWND
    user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + [w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    user32.DestroyWindow.argtypes = user32.SetForegroundWindow.argtypes = [w.HWND]
    com = ole32.CoInitializeEx(None, 2) >= 0
    # невидимый владелец «поверх всех окон», иначе диалог откроется позади браузера
    owner = user32.CreateWindowExW(0x8 | 0x80, "STATIC", "SIQ Studio", 0x80000000, 0, 0, 0, 0, None, None, None, None)
    try:
        user32.SetForegroundWindow(owner)
        buf = ctypes.create_unicode_buffer(name, 32768)
        o = OPENFILENAME(lStructSize=ctypes.sizeof(OPENFILENAME), hwndOwner=owner, lpstrFilter="Пакеты SIGame (*.siq)\0*.siq\0Все файлы\0*.*\0",
                         nFilterIndex=1, lpstrFile=ctypes.cast(buf, w.LPWSTR), nMaxFile=len(buf), lpstrInitialDir=folder, lpstrTitle=title,
                         lpstrDefExt="siq", Flags=0x80000 | 0x8 | 0x4 | 0x800 | (0x2 if save else 0x1000))
        if (comdlg32.GetSaveFileNameW if save else comdlg32.GetOpenFileNameW)(ctypes.byref(o)):
            return buf.value
        err = comdlg32.CommDlgExtendedError()
        if err: raise RuntimeError(f"Windows не показала окно выбора файла (код {err:#x})")
        return None
    finally:
        user32.DestroyWindow(owner)
        if com: ole32.CoUninitialize()


def ask_file(save, folder, name=""):
    """Системный диалог открытия или сохранения. Возвращает путь или None, если выбор отменён."""
    title = "Сохранить пакет" if save else "Открыть пакет"
    if WINDOWS:
        path = win_ask_file(save, title, folder, name)
        return os.path.normpath(path) if path else None
    if shutil.which("kdialog"):
        r = run(["kdialog", "--title", title, "--getsavefilename" if save else "--getopenfilename",
                 os.path.join(folder, name) if save else folder, "Пакеты SIGame (*.siq)"])
    elif shutil.which("zenity"):
        r = run(["zenity", "--file-selection", "--title", title, "--filename", os.path.join(folder, name),
                 "--file-filter", "Пакеты SIGame | *.siq", *(["--save"] if save else [])])
    else:
        r = run([sys.executable, "-X", "utf8", "-c", TK_DIALOG, "save" if save else "open", title, folder, name])
        if r.returncode != 0:
            raise RuntimeError("не удалось показать окно выбора файла: нужен kdialog, zenity или модуль tkinter для Python")
    path = r.stdout.strip("\r\n")
    return os.path.normpath(path) if r.returncode == 0 and path else None


def show_error(text):
    if WINDOWS:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "SIQ Studio", 0x10)
    elif shutil.which("kdialog"):
        run(["kdialog", "--error", text])
    elif shutil.which("zenity"):
        run(["zenity", "--error", "--no-markup", "--text", text])


def tool(name):
    """ffmpeg и ffprobe ищутся рядом с программой, затем в PATH."""
    exe = name + (".exe" if WINDOWS else "")
    for d in (HERE, os.path.join(HERE, "runtime", "ffmpeg")):
        if os.path.isfile(os.path.join(d, exe)):
            return os.path.join(d, exe)
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"не найден {name}. Как его установить, написано в README; затем перезапустите SIQ Studio")
    return found


def ffmpeg(args):
    r = run([tool("ffmpeg"), "-v", "error", "-y", *args])
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr.strip()[-300:])


def compress(cat, name):
    m = PKG.media[(cat, name)]
    src = m["file"]; ext = os.path.splitext(name)[1]
    out = PKG._slot(name)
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
            PKG.replace_file(m, out)
        return {"before": before, "after": min(before, best or before)}
    finally:
        if m["file"] != out and os.path.exists(out): os.remove(out)


def probe(cat, name):
    f = PKG.media[(cat, name)]["file"]
    r = run([tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0:s=x", f])
    m = re.match(r"(\d+)x(\d+)", r.stdout.strip())
    return {"width": int(m.group(1)), "height": int(m.group(2)), "size": os.path.getsize(f)} if m else {"width": 0, "height": 0, "size": os.path.getsize(f)}


def resize(cat, name, target, quality="normal"):
    """Уменьшает высоту видео или длинную сторону картинки до target пикселей. Файл заменяется всегда."""
    m = PKG.media[(cat, name)]
    src = m["file"]; ext = os.path.splitext(name)[1]
    out = PKG._slot(name)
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
        PKG.replace_file(m, out)
        res = probe(cat, name); res["before"] = before
        return res
    finally:
        if m["file"] != out and os.path.exists(out): os.remove(out)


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
    src = m["file"]; ext = os.path.splitext(name)[1]
    out = PKG._slot(name)
    af = "loudnorm=I=-14:TP=-1.5:LRA=11"
    try:
        if cat == "Video":
            ffmpeg(["-i", src, "-c:v", "copy", "-af", af, "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", out])
        else:
            ffmpeg(["-i", src, "-vn", "-af", af, "-ar", "44100", "-b:a", "160k", out])
        PKG.replace_file(m, out)
        return {"size": os.path.getsize(out)}
    finally:
        if m["file"] != out and os.path.exists(out): os.remove(out)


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
        self.send_header("Content-Type", MIME.get(os.path.splitext(name)[1].lower()) or mimetypes.guess_type(name)[0] or "application/octet-stream")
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
        except ConnectionError:
            pass

    def do_POST(self):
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
                pinged.set()
                return self.send_json({"ok": True})
            with LOCK:
                if path == "api/save":
                    target = PKG.path
                    if data.get("saveAs") or not target:
                        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", data.get("suggest") or "Новый пакет").strip(" .") + ".siq"
                        folder, name = os.path.split(target) if target else (documents_dir(), name)
                        target = ask_file(True, folder, name)
                        if not target: return self.send_json({"cancelled": True})
                        if not target.lower().endswith(".siq"): target += ".siq"
                    size = PKG.save(data["xml"], target)
                    return self.send_json({"path": PKG.path, "size": size, "xml": PKG.xml})
                if path == "api/open":
                    p = data.get("path") or ask_file(False, os.path.dirname(PKG.path) if PKG.path else documents_dir())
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


def watchdog():
    """Завершает программу через 10 минут после закрытия вкладки. Время сна компьютера не считается."""
    idle = 0
    while True:
        time.sleep(15)
        idle = 0 if pinged.is_set() else idle + 15
        pinged.clear()
        if idle > 600:
            shutil.rmtree(PKG.work, ignore_errors=True)
            os._exit(0)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        try:
            PKG.load(args[0])
        except Exception as e:
            print(f"Не удалось открыть {args[0]}: {e}", file=sys.stderr)
            show_error(f"Не удалось открыть пакет:\n{e}")
            shutil.rmtree(PKG.work, ignore_errors=True)
            sys.exit(1)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/{TOKEN}/"
    print(url, flush=True)
    threading.Thread(target=watchdog, daemon=True).start()
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    signal.signal(signal.SIGTERM, signal.default_int_handler)   # при выходе из системы тоже убираем временные файлы
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutil.rmtree(PKG.work, ignore_errors=True)


if __name__ == "__main__":
    main()
