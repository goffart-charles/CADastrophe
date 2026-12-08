"""Exercise the production Windows wait-and-cleanup helper with a stub executable."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

import pytest


@pytest.fixture(scope="module")
def launcher_harness(tmp_path_factory):
    if sys.platform != "win32":
        pytest.skip("Le lanceur de livraison est réservé à Windows.")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        pytest.skip("Compilateur .NET Framework absent.")
    directory = tmp_path_factory.mktemp("update-launcher")
    launcher = Path(__file__).resolve().parents[1] / "build/Launcher.cs"
    harness, setup = directory / "Harness.cs", directory / "Setup.cs"
    harness.write_text("""using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Threading;
class Harness {
    static void Main(string[] args) {
        typeof(Launcher).GetMethod("StartUpdate", BindingFlags.Static | BindingFlags.NonPublic)
            .Invoke(null, new object[] {args[0], args[1], Process.GetCurrentProcess().Id});
        File.WriteAllText(args[2], "helper started");
        var timer = Stopwatch.StartNew();
        while (!File.Exists(args[3]) && timer.ElapsedMilliseconds < 15000) Thread.Sleep(30);
    }
}""", encoding="utf-8")
    setup.write_text("""using System;
using System.IO;
class SetupStub {
    static int Main(string[] args) {
        File.WriteAllLines(Environment.GetEnvironmentVariable("CADASTROPHE_SETUP_MARKER"), args);
        return int.Parse(Environment.GetEnvironmentVariable("CADASTROPHE_STUB_EXIT"));
    }
}""", encoding="utf-8")
    for name, sources, entry in (("Harness", (launcher, harness), "/main:Harness"),
                                 ("Setup", (setup,), "/main:SetupStub")):
        subprocess.run([str(compiler), "/nologo", "/codepage:65001", "/platform:x64",
                        "/reference:System.Windows.Forms.dll", f"/out:{directory / (name+'.exe')}",
                        entry, *map(str, sources)], check=True, capture_output=True, timeout=15)
    return directory


def wait_for(condition, *, timeout=15):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if condition():
            return
        sleep(.05)
    assert condition(), "Le transfert au programme de mise à jour n’a pas abouti à temps."


@pytest.mark.parametrize("installer_exit", [0, 2])
def test_updates_launcher_waits_and_removes_installer_after_success_or_cancel(launcher_harness, tmp_path, installer_exit):
    from shutil import copyfile

    target = tmp_path / "Installé avec l'accent"
    folder = tmp_path / "Cache avec l'accent"
    folder.mkdir()
    installer = folder / "CADastrophe-0.2.10-windows-x64-setup.exe"
    copyfile(launcher_harness / "Setup.exe", installer)
    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    (folder / "install.txt").write_text(f"{installer.name}\n{digest}\n", encoding="ascii")
    started, finish, marker = (tmp_path / name for name in ("started", "finish", "marker"))
    local = tmp_path / "local"
    env = dict(os.environ, LOCALAPPDATA=str(local), CADASTROPHE_SETUP_MARKER=str(marker),
               CADASTROPHE_STUB_EXIT=str(installer_exit))
    with subprocess.Popen([str(launcher_harness / "Harness.exe"), str(target), str(folder),
                           str(started), str(finish)], env=env) as process:
        try:
            wait_for(started.exists)
            assert process.poll() is None and not marker.exists() and installer.exists()
        finally:
            finish.touch()
        assert process.wait(timeout=15) == 0
    wait_for(lambda: not folder.exists())
    assert marker.read_text(encoding="utf-8").splitlines() == [
        f"/DIR={target}", "/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS"]
    if installer_exit:
        assert str(installer_exit) in (local / "CADastrophe/logs/update.log").read_text()
