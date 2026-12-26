#!/bin/bash
# Ставит SIQ Studio для текущего пользователя: команда siqedit, пункт в меню, открытие файлов .siq.
set -e
src="$(cd "$(dirname "$0")" && pwd)"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
bin="$HOME/.local/bin"
mkdir -p "$data/siqedit" "$data/applications" "$data/mime/packages" "$bin"
install -m 644 "$src/siqedit.py" "$src/index.html" "$data/siqedit/"

cat > "$bin/siqedit" <<END
#!/bin/bash
exec python3 "$data/siqedit/siqedit.py" "\$@"
END
chmod +x "$bin/siqedit"

cat > "$data/mime/packages/sigame-siq.xml" <<'END'
<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-sigame-package">
    <comment>SIGame package</comment>
    <comment xml:lang="ru">Пакет вопросов SIGame</comment>
    <sub-class-of type="application/zip"/>
    <glob pattern="*.siq" weight="80"/>
  </mime-type>
</mime-info>
END

cat > "$data/applications/siqedit.desktop" <<END
[Desktop Entry]
Type=Application
Name=SIQ Studio
GenericName=Редактор пакетов SIGame
Comment=Редактор пакетов SIGame (.siq) с интерфейсом в браузере
Exec="$bin/siqedit" %f
Icon=applications-education
Categories=Game;Education;
MimeType=application/x-sigame-package;
Terminal=false
END

update-mime-database "$data/mime" 2>/dev/null || true
update-desktop-database "$data/applications" 2>/dev/null || true
xdg-mime default siqedit.desktop application/x-sigame-package 2>/dev/null || true

echo "SIQ Studio установлен. Запуск: $bin/siqedit [файл.siq] или двойной щелчок по файлу .siq"
command -v ffmpeg >/dev/null || echo "Не найден ffmpeg: без него не работают обрезка, сжатие, смена разрешения и громкость."
