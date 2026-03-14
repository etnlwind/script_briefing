# Deploy notes

## Recommended repo contents
- `briefing.py`
- `README.md`
- `DEPLOY.md`
- `.gitignore`
- `config/`
- `launchd/`
- `run_check.sh`
- `run_digest.sh`

Do **not** commit runtime files like `logs/`, `state/`, tokens, or local env files.

## Runtime env
Required environment variables for Telegram sending:
- `TG_BOT_TOKEN`
- `TG_CHAT_ID`

## Suggested schedules
- `check`: every 10–20 minutes
- `digest`: twice a day
- `audit`: optional, twice a day or less

## Deployment patterns
### macOS launchd
Use the example plist files in `launchd/` and inject environment values via wrapper scripts or env files.

### cron
Use `run_check.sh` / `run_digest.sh` from cron, with environment variables exported securely.

## Message prefix behavior
Script-originated messages are prefixed with `[clawra]`.
If API-style marking is requested, they become `[clawra] [API] ...`.
