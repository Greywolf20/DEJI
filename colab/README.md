# Google Colab setup

1. Build the archive: `python scripts/make_colab_zip.py` (creates `colab/DEJI-master-colab.zip`; it is git-ignored).
2. Open `12_hour_scanner.ipynb` in Colab.
3. In Colab Secrets add `BASE_RPC_HTTP` with your Base HTTP RPC URL and enable notebook access.
4. Edit the settings cell (defaults to a 15-minute smoke test), then run the cells in order and upload the zip when asked.
5. For the full run set `DURATION_HOURS = 12`. Later runs resume from the saved cursor.
6. Reports and the discovery cursor live in `MyDrive/basearb-scanner/`.

This is a read-only paper scanner. Colab may disconnect before 12 hours, and the browser tab must stay open. Gas cost defaults to zero, so reported profit is gross of gas.
