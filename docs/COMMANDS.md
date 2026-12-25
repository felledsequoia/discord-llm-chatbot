# Commands

| Command | Description | Options | Example | Required Perms | Cooldown | Notes |
| ------- | ----------- | ------- | ------- | -------------- | -------- | ----- |
| `!img <prompt>` | Generate images from text | `prompt` | `!img sunset` | Send Messages | 5s | alias `!image` |
| `!chat <text>` | Talk to the bot without a mention | `text` | `!chat hello` | Send Messages | 0 | |
| `!search <query>` | Search the web | `query` | `!search docs` | Send Messages | 3s | |
| `!ss <url>` | Screenshot a webpage | `url` | `!ss https://example.com` | Send Messages, Attach Files | 3s | Requires Playwright |
| `!watch <url>` | Transcribe video/audio | `url` | `!watch https://youtu.be/...` | Send Messages | 10s | aliases `!transcribe`,`!listen` |
| `!video-help` | Show video command help | – | `!video-help` | Send Messages | 0 | alias `!watch-help` |
| `!video-cache` | Show video cache info | – | `!video-cache` | Manage Guild | 0 | admin |
| `!tts <text>` | One-off TTS or toggle (`on`,`off`,`all`) | varies | `!tts hello` | Send Messages | 5s | group command |
| `!say <text>` | Echo text using TTS | `text` | `!say hi` | Send Messages | 5s | |
| `!speak [text]` | Next response TTS or speak text | `text` | `!speak hello` | Send Messages | 5s | |
| `!memory add/list/clear` | Save something about you, list what is saved, or erase it all | `content` | `!memory add likes cats` | Send Messages | 10s for `add` | `clear` asks you to type `yes` |
| `!memory-search <query>` | Find your memories by meaning or by words | `query` | `!memory-search pets` | Send Messages | 0 | |
| `!memory-del <id or words>` | Erase one of your memories for good | the id that `!memory list` shows, or words from it | `!memory-del a1b2c3d4` | Send Messages | 0 | several matches: it lists them and erases none |
| `!memory-wipe` | Erase all your memories for good, without asking first | – | `!memory-wipe` | Send Messages | 120s | |
| `!memory-disable` / `!memory-enable` | Stop or restart learning, saving and using memories about you | – | `!memory-disable` | in a server: Admin; in a DM: everyone | 0 | |
| `!server-memory add/list/clear` | Save something the bot should know in every answer in this server, list it, or erase it all | `content` | `!server-memory add we meet on fridays` | Administrator | 0 | `clear` asks you to type `yes` |
| `!context_reset` | Forget the stored messages of this chat | – | `!context_reset` | Send Messages | 0 | |
| `!context_stats` | Show what is stored of this chat | – | `!context_stats` | Send Messages | 0 | |
| `!context_help` | Explain the chat history | – | `!context_help` | Send Messages | 0 | |
| `!privacy_optout` | Delete your messages from the chat history and store no new ones | – | `!privacy_optout` | Send Messages | 0 | long-term memories: `!memory-disable` |
| `!privacy_optin` | Store your messages in the chat history again | – | `!privacy_optin` | Send Messages | 0 | |
| `!reload-config` | Reload configuration from disk | – | `!reload-config` | Manage Guild | 0 | admin |
| `!config-status` | Show current configuration | – | `!config-status` | Manage Guild | 0 | admin |
| `!config-help` | Show config help | – | `!config-help` | Manage Guild | 0 | admin |
| `!alert` | Compose admin alert in DMs | interactive | `!alert` | Admin | 0 | DM only |
| `!rag <subcommand>` | RAG management (`status`,`search`,`bootstrap`,...) | subcommand | `!rag status` | Admin | varies | admin |
| `!ping` | Check bot responsiveness | – | `!ping` | Send Messages | 0 | diagnostic |

Interaction components such as buttons or modals may be presented during command execution (screenshots TBD).

### Error Messages
- `This command is on cooldown.` – wait and retry.
- `I lack permissions to send messages.` – bot missing channel permissions.
- No answer at all – there is no such command.
