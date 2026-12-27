# WinCheck 빌드

Windows x64에서 Python 3.14와 Rust 1.101의 x86_64-pc-windows-gnu 도구 체인을 사용했습니다. 배포할 때는 dist 폴더에 만들어진 WinCheck.exe 하나만 필요합니다.

아래 명령은 source 폴더에서 PowerShell로 실행합니다. 포함된 wincheck_scan.exe를 그대로 쓴다면 python -m venv부터 시작하세요.

```powershell
$env:Path = "$(rustc --print sysroot)\lib\rustlib\x86_64-pc-windows-gnu\bin;$env:Path"
rust-lld -flavor link /lib /def:pdh.def /machine:x64 /out:libpdh.a
rustc --edition 2021 -O -C strip=symbols -C panic=abort -C linker=rust-lld -C link-self-contained=yes scan.rs -L . -o wincheck_scan.exe
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -m unittest -v
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm WinCheck.spec
```

Rust 검사기는 파일 목록과 용량을 집계하고 Windows 성능 카운터에서 GPU 메모리 사용량을 읽습니다. GPU 측정값이 없으면 PowerShell의 CIM 조회를 시도합니다. 임시 파일 검사기가 실행되지 않으면 Python 검사로 전환합니다. 드라이브 분석에는 Rust 검사기가 필요합니다. 표시 용량은 파일 크기의 합계이며 압축이나 하드 링크 때문에 실제 디스크 사용량과 다를 수 있습니다.
