"""Проверки без браузера: python -m unittest discover -s tests -v (нужен ffmpeg)."""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile, threading, unittest, urllib.error, urllib.parse, urllib.request, zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import siqedit as S

XML = ('<?xml version="1.0" encoding="utf-8"?><package name="Тест" version="5" xmlns="' + S.NS + '"><files></files><rounds><round name="1"><themes>'
       '<theme name="Т"><questions><question price="100"><params><param name="question" type="content">'
       '<item type="video" isRef="True">ролик (1).mp4</item></param></params><right><answer>да</answer></right></question></questions></theme>'
       '</themes></round></rounds></package>')


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="siq тест ")
        j = lambda n: os.path.join(cls.dir, n)
        S.ffmpeg(["-f", "lavfi", "-i", "testsrc=s=1280x720:d=4:r=30", "-f", "lavfi", "-i", "sine=d=4", "-c:v", "libx264", "-crf", "5",
                  "-pix_fmt", "yuv420p", "-c:a", "aac", j("v.mp4")])
        S.ffmpeg(["-f", "lavfi", "-i", "testsrc=s=1600x900", "-frames:v", "1", j("i.png")])
        S.ffmpeg(["-f", "lavfi", "-i", "sine=d=4", "-b:a", "192k", j("a.mp3")])
        cls.siq = j("Пакет вопросов.siq")
        with zipfile.ZipFile(cls.siq, "w") as z:
            z.writestr("content.xml", XML)
            z.write(j("v.mp4"), "Video/" + urllib.parse.quote("ролик (1).mp4", safe=S.ZIP_SAFE))
            z.write(j("i.png"), "Images/i.png")
            z.write(j("a.mp3"), "Audio/a.mp3")
            z.writestr("quality.marker", "x")
        cls.server = S.ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/{S.TOKEN}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True); shutil.rmtree(S.PKG.work, ignore_errors=True)

    def setUp(self):
        S.PKG.load(self.siq)

    def post(self, path, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        try:
            return json.load(urllib.request.urlopen(self.base + "api/" + path, data=data))
        except urllib.error.HTTPError as e:
            return json.load(e)

    def media(self, cat, name, **headers):
        return urllib.request.urlopen(urllib.request.Request(self.base + "media/" + cat + "/" + urllib.parse.quote(name), headers=headers))

    def duration(self, cat, name):
        return float(S.run([S.tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", S.PKG.media[(cat, name)]["file"]]).stdout)

    def test_page_and_token(self):
        self.assertIn("SIQ Studio", urllib.request.urlopen(self.base).read().decode())
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base.replace(S.TOKEN, "x") + "api/state")

    def test_media_type_and_range(self):
        r = self.media("Video", "ролик (1).mp4", Range="bytes=10-19")
        self.assertEqual((r.status, len(r.read()), r.headers["Content-Type"]), (206, 10, "video/mp4"))
        self.assertEqual(self.media("Audio", "a.mp3").headers["Content-Type"], "audio/mpeg")

    def test_save_roundtrip(self):
        out = os.path.join(self.dir, "копия.siq")
        shutil.copy(self.siq, out); S.PKG.load(out)
        r = self.post("save", {"xml": S.PKG.xml.replace("да", "нет")})
        self.assertNotIn("error", r)
        self.assertTrue(os.path.exists(out + ".bak")); self.assertFalse(os.path.exists(out + ".tmp"))
        with zipfile.ZipFile(self.siq) as a, zipfile.ZipFile(out) as b:
            self.assertEqual(sorted(a.namelist()), sorted(b.namelist()))
            for n in a.namelist():
                if n != "content.xml": self.assertEqual(a.read(n), b.read(n))
            xml = b.read("content.xml").decode("utf-8-sig")
            self.assertIn("<answer>нет</answer>", xml)
            files = re.findall(r'<file name="([^"]+)" hash="([^"]+)"', xml)
            self.assertEqual(len(files), 3)
            for n, h in files:
                self.assertEqual(hashlib.sha256(b.read(urllib.parse.quote(n, safe=S.ZIP_SAFE))).hexdigest().upper(), h)

    def test_processing_while_file_is_open(self):
        """Браузер держит ролик открытым; в Windows такой файл нельзя ни удалить, ни заменить."""
        for cat, name, path, extra in (("Video", "ролик (1).mp4", "resize", {"target": 360}), ("Video", "ролик (1).mp4", "normalize", {}),
                                       ("Video", "ролик (1).mp4", "compress", {}), ("Images", "i.png", "resize", {"target": 640}),
                                       ("Audio", "a.mp3", "normalize", {}), ("Audio", "a.mp3", "compress", {})):
            with self.subTest(path=path, cat=cat), open(S.PKG.media[(cat, name)]["file"], "rb"):
                r = self.post(path, {"cat": cat, "name": name, **extra})
                self.assertNotIn("error", r)
                self.assertGreater(len(self.media(cat, name).read()), 0)
        self.assertEqual(self.post("probe", {"cat": "Video", "name": "ролик (1).mp4"})["height"], 360)
        self.assertEqual(self.post("probe", {"cat": "Images", "name": "i.png"})["width"], 640)

    def test_cut(self):
        for cat, name in (("Video", "ролик (1).mp4"), ("Audio", "a.mp3")):
            r = self.post("cut", {"cat": cat, "name": name, "start": 1, "end": 3, "suffix": "-вопрос"})
            self.assertNotIn("error", r)
            self.assertAlmostEqual(self.duration(cat, r["name"]), 2, delta=0.15)

    def test_upload_and_delete(self):
        q = urllib.parse.urlencode({"cat": "Images", "name": "вставка.png"})
        self.assertEqual(self.post("upload?" + q, b"abc")["name"], "вставка.png")
        self.assertEqual(self.post("upload?" + q, b"abc")["name"], "вставка_1.png")
        self.post("delete-media", {"items": [{"cat": "Images", "name": "вставка.png"}]})
        self.assertNotIn(("Images", "вставка.png"), S.PKG.media)

    def test_dialogs(self):
        with mock.patch.object(S, "ask_file", return_value=None) as ask:
            self.assertTrue(self.post("open", {})["cancelled"])
            self.post("new", {})
            self.assertTrue(self.post("save", {"xml": S.PKG.xml, "suggest": 'Что? Где: "Когда"'})["cancelled"])
            self.assertEqual(ask.call_args[0][2], "Что_ Где_ _Когда_.siq")
        out = os.path.join(self.dir, "новый")
        with mock.patch.object(S, "ask_file", return_value=out):
            self.assertEqual(self.post("save", {"xml": S.PKG.xml})["path"], os.path.abspath(out + ".siq"))

    def test_platform_helpers(self):
        self.assertTrue(os.path.isdir(S.documents_dir())); self.assertTrue(os.path.isdir(S.work_root()))
        r = S.run([sys.executable, "-X", "utf8", "-c", "import sys; sys.stdout.write(sys.argv[1])", "C:/Пакеты/ё.siq"])
        self.assertEqual(r.stdout, "C:/Пакеты/ё.siq")
        compile(S.TK_DIALOG, "dialog", "exec")

    @unittest.skipUnless(S.WINDOWS, "только Windows")
    def test_windows_dialog(self):
        """Настоящее окно выбора файла: тест сам нажимает в нём «ОК» или «Отмена»."""
        import ctypes, time
        user32 = ctypes.WinDLL("user32"); user32.FindWindowW.restype = ctypes.c_void_p
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]

        def press(title, button):
            end = time.time() + 20
            while time.time() < end:
                hwnd = user32.FindWindowW("#32770", title)
                if hwnd:
                    time.sleep(1.5); user32.PostMessageW(hwnd, 0x111, button, 0)
                time.sleep(0.5)
                if hwnd and not user32.FindWindowW("#32770", title): return

        for save, title, name, button, want in ((True, "Сохранить пакет", "Новый пакет.siq", 1, "Новый пакет.siq"),
                                                (False, "Открыть пакет", "", 2, None)):
            with self.subTest(title=title):
                t = threading.Thread(target=press, args=(title, button), daemon=True); t.start()
                got = S.ask_file(save, self.dir, name); t.join()
                self.assertEqual(got and os.path.basename(got), want)
                if want: self.assertTrue(os.path.samefile(os.path.dirname(got), self.dir))

    def test_missing_ffmpeg(self):
        with mock.patch.object(S.shutil, "which", return_value=None), mock.patch.object(S.os.path, "isfile", return_value=False):
            self.assertIn("ffmpeg", self.post("compress", {"cat": "Audio", "name": "a.mp3"})["error"])


if __name__ == "__main__":
    unittest.main()
