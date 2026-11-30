from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from .catalog import PROVIDER_CATALOG
from .environment import LoginShellEnvironment


def provider_descriptors(
    environment: LoginShellEnvironment,
) -> tuple:
    descriptors = []
    for descriptor in PROVIDER_CATALOG:
        if descriptor.detected_by_credential:
            continue
        indicators = list(descriptor.installation_indicators)
        if descriptor.provider_id == "claude":
            if config_dir := environment.value("CLAUDE_CONFIG_DIR"):
                indicators.insert(0, config_dir)
        elif descriptor.provider_id == "codex":
            if codex_home := environment.value("CODEX_HOME"):
                indicators.insert(0, codex_home)
        elif descriptor.provider_id == "cursor":
            if config_home := environment.value("XDG_CONFIG_HOME"):
                indicators.insert(0, str(Path(config_home) / "cursor" / "auth.json"))
                indicators.insert(0, str(Path(config_home) / "Cursor"))
        descriptors.append((
            descriptor.provider_id,
            descriptor.executable_names,
            tuple(dict.fromkeys(indicators)),
        ))
    return tuple(descriptors)


def _has_credential(provider_id: str, environment: LoginShellEnvironment) -> bool:
    if provider_id == "zai":
        from ..providers.zai import ZAIAuthStore

        return ZAIAuthStore(environment).load_credential() is not None
    if provider_id == "tokenharbor":
        from ..providers.tokenharbor import TokenHarborAuthStore

        return TokenHarborAuthStore(environment).load_credential() is not None
    return False


def detect_installed_providers(
    environment: LoginShellEnvironment | None = None,
    *,
    exists: Callable[[Path], bool] = Path.exists,
    executable: Callable[[Path], bool] | None = None,
    credential_detector: Optional[Callable[[str, LoginShellEnvironment], bool]] = None,
) -> set[str]:
    environment = environment or LoginShellEnvironment()
    search_path_reader = getattr(environment, "search_path", None)
    search_path = (
        search_path_reader()
        if callable(search_path_reader)
        else environment.value("PATH") or ""
    )
    path_entries = [
        Path(os.path.expanduser(entry))
        for entry in search_path.split(os.pathsep)
        if entry
    ]
    is_executable = executable or _is_executable_file
    has_credential = credential_detector or _has_credential

    installed: set[str] = set()
    for provider_id, executable_names, installation_indicators in provider_descriptors(environment):
        has_executable = any(
            is_executable(directory / name)
            for directory in path_entries
            for name in executable_names
        )
        has_indicator = any(
            exists(Path(os.path.expanduser(path)))
            for path in installation_indicators
        )
        if has_executable or has_indicator:
            installed.add(provider_id)
    for descriptor in PROVIDER_CATALOG:
        if descriptor.detected_by_credential and has_credential(
            descriptor.provider_id,
            environment,
        ):
            installed.add(descriptor.provider_id)
    return installed


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)
