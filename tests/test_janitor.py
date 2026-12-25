"""What the janitor may delete."""

from __future__ import annotations

from pathlib import Path

from bot.janitor import Janitor


def test_the_speech_models_are_kept() -> None:
    """They went a day after each download, so the next clip waited for a new copy. [PA]"""
    janitor = Janitor()
    janitor._load_policies_from_config()
    models = Path("stt/cache").resolve()
    assert janitor._policies
    for name, policy in janitor._policies.items():
        assert not models.is_relative_to(Path(policy.path).resolve()), name
