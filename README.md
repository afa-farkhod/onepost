# onepost

> [!NOTE]  
> Write an announcement once in Markdown and send it to every Telegram and Slack channel that should get it, with preview, confirmation, no duplicates, and resume.

```bash
onepost send post.md --type upgrade --dry-run   # preview: who gets it and how it looks
onepost send post.md --type upgrade             # send, after you confirm
onepost status                                  # see what was delivered
onepost ui                                      # or do all of it in the browser
```

Setup and day-to-day use are covered in **[docs/GUIDE.md](docs/GUIDE.md)**.

## Reference

- [Apprise](https://github.com/caronc/apprise) - Push Notifications that work with just about every platform
