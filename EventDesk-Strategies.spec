from pathlib import Path

desktop = Path(SPECPATH) / "desktop"
analysis = Analysis(
    [str(desktop / "app.py")],
    pathex=[str(desktop)],
    datas=[
        (str(desktop / "meeting_signal_model.json"), "."),
        (str(desktop / "factor7_runtime" / "regime_mix_model.json"), "factor7_runtime"),
    ],
    binaries=[],
    hiddenimports=[],
    excludes=[],
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, analysis.binaries, analysis.datas, [],
    name="EventDesk-Strategies-v0.5.2", icon=str(desktop / "app.ico"),
    console=False, upx=False,
)
