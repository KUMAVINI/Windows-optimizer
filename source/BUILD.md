# WinCheck 빌드

Windows x64에서 Python 3.14와 Rust 1.101의 x86_64-pc-windows-gnu 도구 체인을 사용했습니다. 배포할 때는 dist 폴더에 만들어진 WinCheck.exe 하나만 필요합니다. 실행할 때마다 압축을 풀기 때문에, 쓰지 않는 Qt 파일(3D, 네트워크, 다른 언어)은 WinCheck.spec에서 뺍니다.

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

테스트는 임시 폴더와 레지스트리의 임시 키만 사용하며 PC의 파일, 시작 앱, 설정을 바꾸지 않습니다.

Rust 검사기는 드라이브 분석에 쓰는 폴더별 용량과 큰 파일을 한 번에 집계합니다(scan.rs). 관리자 권한이 있으면 NTFS 드라이브의 마스터 파일 테이블을 읽어 폴더를 하나씩 열지 않고(file_table.rs), 읽을 수 없으면 폴더를 여는 방식으로 넘어갑니다. 또 Windows 성능 카운터에서 GPU 메모리 사용량을 읽습니다. GPU 측정값이 없으면 PowerShell의 CIM 조회를 시도합니다. 표시 용량은 파일 크기의 합계이며 압축이나 하드 링크 때문에 실제 디스크 사용량과 다를 수 있습니다. 클라우드에만 있는 파일은 0으로 계산합니다.
