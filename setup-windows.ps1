# Первый запуск SIQ Studio в Windows: скачивает Python и ffmpeg в папку runtime рядом с программой.
# Права администратора не нужны, в систему ничего не устанавливается. Чтобы всё убрать, удалите папку программы.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.IO.Compression.FileSystem

$root = $PSScriptRoot
$runtime = Join-Path $root "runtime"
$python = @{
  Name = "Python 3.14.11"; Size = "12 МБ"
  Url  = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
  Hash = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
}
$ffmpeg = @{
  Name = "ffmpeg 9.1"; Size = "114 МБ"
  Url  = "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip"
  Hash = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
}

function Install-Package($pkg, $dir, $pattern) {
  Write-Host "Скачиваю $($pkg.Name), $($pkg.Size)..."
  $zip = Join-Path $runtime "$dir.zip"
  $new = Join-Path $runtime "$dir.new"
  $dst = Join-Path $runtime $dir
  try {
    if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
      Push-Location -LiteralPath $runtime
      try { & curl.exe -fL --retry 3 --progress-bar -o "$dir.zip" $pkg.Url } finally { Pop-Location }
      if ($LASTEXITCODE -ne 0) { throw "не удалось скачать файл (код curl $LASTEXITCODE)" }
    } else {
      Invoke-WebRequest -UseBasicParsing -Uri $pkg.Url -OutFile $zip
    }
    # не Get-FileHash: при запуске из PowerShell 7 старый PowerShell его не находит
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($zip)
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($stream)) -replace "-", "" } finally { $stream.Dispose(); $sha.Dispose() }
    if ($hash -ne $pkg.Hash) { throw "контрольная сумма скачанного файла не совпала" }
    Write-Host "Распаковываю..."
    if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
    [void][IO.Directory]::CreateDirectory($new)
    $archive = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
      foreach ($e in $archive.Entries) {
        if ($e.Name -and $e.FullName -match $pattern) { [IO.Compression.ZipFileExtensions]::ExtractToFile($e, (Join-Path $new $e.Name), $true) }
      }
    } finally { $archive.Dispose() }
    if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
    [IO.Directory]::Move($new, $dst)
  } finally {
    if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
  }
}

function Wait-Key { if (-not $env:SIQEDIT_NO_PAUSE) { [void](Read-Host "Нажмите Enter") } }

Write-Host "SIQ Studio: первый запуск. Нужные программы скачаются один раз, это займёт несколько минут."
Write-Host ""
try {
  if (-not [Environment]::Is64BitOperatingSystem) { throw "нужна 64-разрядная Windows" }
  [void][IO.Directory]::CreateDirectory($runtime)
  if (-not (Test-Path -LiteralPath (Join-Path $runtime "python\pythonw.exe"))) { Install-Package $python "python" "^[^/]+$" }
} catch {
  Write-Host ""
  Write-Host "Не получилось подготовить Python: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host "Проверьте интернет и запустите siqedit.bat ещё раз."
  Wait-Key
  exit 1
}
try {
  $have = (Test-Path -LiteralPath (Join-Path $runtime "ffmpeg\ffmpeg.exe")) -or (Test-Path -LiteralPath (Join-Path $root "ffmpeg.exe")) -or (Get-Command ffmpeg.exe -ErrorAction SilentlyContinue)
  if (-not $have) { Install-Package $ffmpeg "ffmpeg" "/(bin/(ffmpeg|ffprobe)\.exe|LICENSE[^/]*)$" }
} catch {
  Write-Host ""
  Write-Host "Не получилось скачать ffmpeg: $($_.Exception.Message)" -ForegroundColor Yellow
  Write-Host "Редактор откроется, но без обрезки, сжатия, смены разрешения и громкости. При следующем запуске попробую снова."
  Wait-Key
}
Write-Host "Готово, открываю SIQ Studio в браузере."
