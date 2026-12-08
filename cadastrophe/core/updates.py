"""Release selection and the one-shot handoff to the installed Windows launcher."""
from cadastrophe.i18n import tr
from dataclasses import dataclass
import json
from pathlib import Path
import re


REPOSITORY = "goffart-charles/CADastrophe"
RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
MAX_INSTALLER_BYTES = 2 * 1024**3
HANDOFF_ENV = "CADASTROPHE_UPDATE_HANDOFF"
INSTALL_EXIT_CODE = 42


def version_key(version):
    if not isinstance(version, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,7})(\.(0|[1-9][0-9]{0,7})){2}", version):
        raise ValueError(tr("Version de CADastrophe invalide."))
    return tuple(map(int, version.split(".")))


@dataclass(frozen=True)
class AvailableUpdate:
    version: str
    filename: str
    download_url: str
    release_url: str
    size: int
    sha256: str


def select_release(data, installed_version):
    """Accept only the expected Windows asset of a newer stable release."""
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError(tr("La réponse ne désigne pas une version stable."))
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError(tr("Version publiée invalide."))
    version = tag[1:]
    if version_key(version) <= version_key(installed_version):
        return None
    filename = f"CADastrophe-{version}-windows-x64-setup.exe"
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise ValueError(tr("Liste des fichiers de la version invalide."))
    matches = [item for item in assets if isinstance(item, dict) and item.get("name") == filename]
    if len(matches) != 1:
        raise ValueError(tr("Cette version ne fournit pas d’installeur Windows identifiable."))
    item = matches[0]
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{filename}"
    digest, size = item.get("digest"), item.get("size")
    if (item.get("state") != "uploaded" or item.get("browser_download_url") != url
            or type(size) is not int or not 0 < size <= MAX_INSTALLER_BYTES
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        raise ValueError(tr("L’installeur n’a pas une adresse, une taille ou une empreinte vérifiable."))
    return AvailableUpdate(version, filename, url, f"https://github.com/{REPOSITORY}/releases/tag/{tag}",
                           size, digest.split(":")[1])


@dataclass(frozen=True)
class InstalledRelease:
    version: str
    handoff: Path

    @classmethod
    def discover(cls, root, handoff):
        if not handoff or not Path(handoff).is_absolute():
            return None
        try:
            data = json.loads((root / "release.json").read_text(encoding="utf-8"))
            version = data["version"]
            version_key(version)
            return cls(version, Path(handoff))
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def arm(self, update):
        if not (self.handoff / update.filename).is_file():
            raise OSError(tr("Installeur introuvable."))
        # The supervising launcher recognises only this one-shot record and
        # independently verifies the file after the application exits.
        ticket = self.handoff / "install.txt"
        file = ticket.open("x", encoding="ascii")
        try:
            with file:
                file.write(f"{update.filename}\n{update.sha256}\n")
        except OSError:
            ticket.unlink(missing_ok=True)
            raise

    def disarm(self):
        (self.handoff / "install.txt").unlink(missing_ok=True)
