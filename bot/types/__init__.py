"""What a typed message can be: the commands, and one parsed command. `money` is a submodule with Money. [CA]"""

from dataclasses import dataclass
from enum import Enum, auto

# Re-export InputModality from the dedicated modality module to maintain
# backward compatibility for legacy imports (e.g., tests importing from bot.types)
from bot.modality import InputModality


class Command(Enum):
    """Enumeration of all supported bot commands."""

    CHAT = auto()  # General chat, default command
    PING = auto()  # A simple command for testing
    HELP = auto()  # Show help message
    STATUS = auto()  # Show operator status
    FEATURE = auto()  # Toggle server features
    INDEX = auto()  # Index text/URLs/attachments into RAG
    SEARCH = auto()  # Online web search
    TTS = auto()  # Toggle TTS on/off for the user
    TTS_ALL = auto()  # Admin-only global TTS toggle
    SPEAK = auto()  # Single TTS response then revert to text
    SAY = auto()  # Say a message in TTS
    MEMORY_ADD = auto()  # Add a memory
    MEMORY_DEL = auto()  # Delete a memory
    MEMORY_SHOW = auto()  # Show memories
    MEMORY_WIPE = auto()  # Wipe memories
    RAG = auto()  # RAG system commands
    RAG_BOOTSTRAP = auto()  # Bootstrap RAG knowledge base
    RAG_SEARCH = auto()  # Search RAG knowledge base
    RAG_STATUS = auto()  # Show RAG system status
    ALERT = auto()  # Admin DM alert system
    IMG = auto()  # Image generation command


@dataclass
class ParsedCommand:
    """Represents a parsed command with its type and cleaned content."""

    command: Command
    cleaned_content: str


__all__ = [
    "Command",
    "InputModality",
    "ParsedCommand",
    "money",
]
