## Troubleshooting

| Message                                                   | Fix                                                                      |
|-----------------------------------------------------------|--------------------------------------------------------------------------|
| `Missing tokens, nothing was sent`                        | Add the token to `.env`, and run from the project folder                 |
| `needs admin with 'Post Messages'` (Telegram)             | Make the bot a channel admin with that right                             |
| `group was upgraded; change its target to ...` (Telegram) | The group's ID changed; update `target`, then resume                     |
| `Telegram: chat not found`                                | Wrong ID, or the bot isn't in the chat                                   |
| `Slack: not_in_channel`                                   | Run `/invite @your-bot` in the channel                                   |
| `Slack: channel_not_found`                                | Wrong ID, or the bot isn't invited to this private channel               |
| `Slack: missing_scope`                                    | Add the scope in the app settings, then reinstall the app                |
| `rate limited for ...`                                    | Wait for the stated time, then run `hubbot resume <run>`                 |
