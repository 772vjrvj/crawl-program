■ 고객
크몽ID : 단정한사계759
가격 : 250,000
날짜 : 2026.03.25
특징 : 동일매물정렬, 날짜,


크몽ID : 특별한연예인1588
가격 : 20,000
날짜 : 2026.03.25
특징 : 


--add-data "원본경로;실행시경로"

개발/로그 확인용이면:
--console `

고객 배포용 GUI면:
--windowed `

```powershell
pyinstaller .\main.py `
--noconfirm `
--clean `
--windowed `
--name "CrawlProgram" `
--icon ".\resources\icons\crawling.ico" `
--version-file ".\docs\src\workers\main\api_krx_nextrade_set_worker\version_info.txt" `
--distpath ".\dist" `
--workpath ".\build" `
--hidden-import "src.workers.main.api_krx_nextrade_set_worker" `
--hidden-import "pandas" `
--hidden-import "openpyxl" `
--collect-all "curl_cffi" `
--exclude-module tkinter `
--exclude-module _tkinter `
--exclude-module tk `
--exclude-module Tcl `
--exclude-module tcl `
--add-data ".\resources\customers\krx_nextrade\db\schema_detail.sql;resources\customers\krx_nextrade\db" `
--add-data ".\resources\customers\common\db\schema_hist.sql;resources\customers\common\db" `
--add-data ".\resources\icons\crawling.ico;resources\icons"
```