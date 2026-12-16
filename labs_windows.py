"""Local paths are resolved only by the Windows instance serving the form."""

import ctypes
import os
import re
import stat
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Iterator

from fastapi import HTTPException, Request
from starlette.datastructures import FormData, UploadFile

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_dialog_lock = Lock()


def require_windows(request: Request) -> None:
    if sys.platform != "win32":
        raise HTTPException(400, "Пути к файлам доступны только на Windows.")
    if (
        not request.client or request.client.host not in LOCAL_HOSTS
        or request.url.hostname not in LOCAL_HOSTS
        or request.headers.get("x-labready-local") != "1"
        or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        raise HTTPException(403, "Откройте LabReady на этом компьютере через 127.0.0.1.")


def local_path(value: str) -> Path:
    value = value.strip().strip('"')
    if sys.platform != "win32" or not re.fullmatch(r'[A-Za-z]:[\\/][^:*?"<>|\x00-\x1f]*', value):
        raise ValueError("Укажите полный путь на локальном диске Windows.")
    path = Path(value)
    # Removable, fixed and RAM disks. Exclude network shares and device paths.
    if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):
        raise ValueError("Выберите доступный локальный диск.")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        if part.endswith((" ", ".")) or Path(part).is_reserved():
            raise ValueError("Недопустимое имя файла или папки.")
        current /= part
        try:
            attributes = current.lstat().st_file_attributes
        except FileNotFoundError:
            continue
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Выберите обычную локальную папку без ссылок и перенаправлений.")
    return path


@contextmanager
def input_errors() -> Iterator[None]:
    try:
        yield
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(422, "Проверьте путь, наличие файлов и права доступа к папке.") from exc


def prepare_output(value: str) -> str:
    with input_errors():
        folder = local_path(value)
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=folder):
            pass
        return str(folder)


def open_upload(stack: ExitStack, path: Path, extensions: tuple[str, ...], limit: int) -> UploadFile:
    if path.suffix.lower() not in extensions or not path.is_file():
        raise ValueError(f"Выберите файл поддерживаемого формата. Проверьте «{path.name}».")
    stream = stack.enter_context(path.open("rb"))
    size = os.fstat(stream.fileno()).st_size
    if not size or size > limit:
        raise ValueError(f"Файл «{path.name}» пуст или превышает {limit // 1024**2} МиБ.")
    return UploadFile(file=stream, filename=path.name, size=size)


@contextmanager
def local_form(
    form: FormData, files: dict[str, str], extensions: tuple[str, ...], limit: int,
) -> Iterator[FormData]:
    with ExitStack() as stack:
        with input_errors():
            items = list(form.multi_items())
            seen = set()
            for key, value in files.items():
                path = local_path(value)
                if key in form or path in seen:
                    raise ValueError(f"Файл «{path.name}» добавлен повторно.")
                seen.add(path)
                items.append((key, open_upload(stack, path, extensions, limit)))
        yield FormData(items)


def preview(value: str, extensions: tuple[str, ...], max_groups: int, max_files: int) -> dict:
    def children(folder: Path) -> list[Path]:
        entries = []
        for child in folder.iterdir():
            if child.name.startswith((".", "~$")):
                continue
            if len(entries) >= 500:
                raise ValueError("Слишком много объектов. Выберите папку с работами одного пакета.")
            # Avoid importing generated reports as new submissions.
            if re.fullmatch(r"Методичка .+ - [0-9a-f-]{36}|Проверка варианта .+ - [0-9a-f-]{36}\.txt", child.name):
                continue
            entries.append(local_path(str(child)))
        return sorted(entries, key=lambda child: child.name.casefold())

    def supported(path: Path) -> bool:
        return path.suffix.lower() in extensions and path.is_file()

    with input_errors():
        source = local_path(value)
        if not source.exists():
            raise ValueError("Файл или папка с работами не найдены.")
        groups = []
        for entry in children(source) if source.is_dir() else [source]:
            if entry.is_dir():
                files = [child for child in children(entry) if supported(child)]
                title = entry.name
            else:
                files = [entry] if supported(entry) else []
                title = entry.stem
            if not files:
                continue
            if len(files) > max_files:
                raise ValueError(f"В папке «{title}» больше {max_files} файлов. Добавьте работы отдельно.")
            if len(groups) >= max_groups:
                raise ValueError(f"В пакете может быть до {max_groups} работ. Выберите меньшую папку.")
            groups.append({"variantId": title[:120], "paths": [str(path) for path in files]})
        if not groups:
            raise ValueError("Нет подходящих работ. Поддерживаются файлы " + ", ".join(extensions))
        return {"submissions": groups}


# Run Tk on its own main thread. The dialog receives no paths or code from the request.
_PICKER = """
import sys
from tkinter import Tk, filedialog
root = Tk()
root.withdraw()
root.attributes('-topmost', True)
if sys.argv[1] == 'file':
    result = filedialog.askopenfilename(parent=root, title='Выберите файл работы')
else:
    result = filedialog.askdirectory(parent=root, title='Выберите папку', mustexist=True)
root.destroy()
sys.stdout.buffer.write(result.encode('utf-8'))
"""


def choose_path(kind: str) -> dict:
    if not _dialog_lock.acquire(blocking=False):
        raise HTTPException(409, "Окно выбора уже открыто.")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-c", _PICKER, kind], capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=180, check=True,
        )
        return {"path": result.stdout.decode("utf-8").replace("/", "\\")}
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "Не удалось открыть окно выбора. Вставьте путь из Проводника.") from exc
    finally:
        _dialog_lock.release()
