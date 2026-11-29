# onepost guide

`onepost` is a command line tool. You write an announcement in a Markdown file, choose
who gets it, and it posts to all of those Telegram and Slack channels.

## Setup

One login can't cover both platforms, so you create **one bot per platform** and can
give them the same name and picture. Then add the bots to each partner channel.

### 1. Install

Requires Python 3.10 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
cp config.example.yaml config.yaml
```

Run `source .venv/bin/activate` again in each new terminal, and run `onepost` from the
project folder, because it looks for `.env`, `config.yaml` and `runs/` there.

### 2. Create the bots

Put each token in `.env`. 

**Telegram**

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, and follow the prompts.
```shell
t.me/onepost_comms_bot
Use this token to access the HTTP API:
910xxxxxxx:AAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```
2. Put the token in `.env` as `TELEGRAM_BOT_TOKEN`.
3. Add the bot to your chats:
   - **Channels:** add it as an **admin** with the **Post Messages** right.
   - **Groups:** add it as a normal member.

**Slack**

1. At [api.slack.com/apps](https://api.slack.com/apps), create an app **from scratch** in
   your workspace.
```shell
OnePostCommsBot
Bot token: xoxxx-11xxxxxxxxxxx-12xxxxxxxxxxxxxxx-q8xxxxxxxxxxxxxxxxxxxxxx
App token: xaxxxx-1-A0xxxxxxxxxxx-12xxxxxxxxxxx-3xxxxxxxxxxxxxxxxxxxxxxxxxxxxx
App ID: Axxxxxxxxxxxxxx
Client ID: 11xxxxxxxxxxxxxx4.1xxxxxxxxxxxxxxxxx
Client Secret: 4xxxxxxxxxxxxxxxxxxxxxxxx
Signing Secret: axxxxxxxxxxxxxxxxxxxxxxx
Verification token: Qxxxxxxxxxxxxxxxxxxxxx
```
2. Under **OAuth & Permissions**, add these bot scopes: `chat:write`, `channels:read` and
   `groups:read`.
3. Install the app, and put the **Bot User OAuth Token** (`xoxb-...`) in `.env` as
   `SLACK_BOT_TOKEN`.
4. In each channel, including shared Slack Connect channels with partners, run
   `/invite @your-bot`.

One token covers one workspace. Partner channels need to be visible from your own
workspace, which is the case for Slack Connect channels. Try one shared channel first,
because a partner's Slack policies could restrict outside apps.

### 3. Find the channel IDs

```bash
onepost discover telegram
onepost discover slack
```

Each command lists the IDs and names of the chats that bot can see.

Telegram only keeps recent activity: up to 24 hours and, in this tool, the oldest 100
unread updates. Run `discover telegram` soon after adding the bot. If a chat is missing,
remove and re-add the bot, or post something in the chat, and run it again.

### 4. Fill in `config.yaml`

Each channel is one entry:

```yaml
destinations:
  - id: test-acme-telegram        # your name for it, used in commands and reports
    platform: telegram            # telegram or slack
    target: "-10xxxxxxxxxxxxx"    # the numeric ID from `onepost discover`
    groups: [test]                # one or more groups you define
```

Then map each kind of post to the groups that should get it:

```yaml
post_types:
  upgrade: [test, rpc]
  proposal: [testcomms]
  security: [test, exchanges]
```

These lists are examples, so change them to match who you actually notify.

Only 1:1 private partner channels belong in the config. `onepost check` warns if a Telegram chat has a
public @username, which usually means a public channel was added by mistake.

Keep your own test channels on each platform in a `test` group, as
`config.example.yaml` does.

### 5. Check everything

```bash
onepost check
```

This posts nothing. It confirms the tokens work and that each channel is reachable. Fix
any line marked `FAIL`.

### 6. Send a test post

```bash
onepost send examples/test-post.md --to test
```

Look at the result in both apps before relying on the tool for a real announcement.

## Sending a post

**1. Write the post.** Keep drafts in `posts/`, which git ignores, so an embargoed notice
can't be committed by accident.

**2. Preview it.** This shows the recipients and each platform's converted text, and sends
nothing:

```bash
onepost send posts/testv2-upgrade.md --type upgrade --dry-run
```

**3. Send it.** Read the list of destinations, then type `yes`:

```bash
onepost send posts/testv2-upgrade.md --type upgrade
```

### Choosing recipients

| You want                                   | Command options                      |
|--------------------------------------------|--------------------------------------|
| The usual recipients for this kind of post | `--type test`                        |
| Specific groups or channels only           | `--to money,exchange-foo-slack`      |
| Every destination in the config            | `--to all`                           |
| A type, plus someone extra                 | `--type proposal --to cex`           |
| A type, minus someone                      | `--type upgrade --exclude exchanges` |

`all` includes every destination, including your test channels, so check the list before
typing `yes`. To leave some out, add `--exclude`, for example `--to all --exclude test`.
It can't be used as a group or destination name.

To see who a type reaches without a post file, run `onepost targets --type upgrade`.

### Security announcements

Every destination is a 1:1 private channel, so an embargoed notice reaches only the
partners in the type's groups. Preview the list before sending:

```bash
onepost send posts/patch.md --type security --dry-run
onepost send posts/patch.md --type security
```

Copies of sent posts are stored in `runs/`, readable only by your user account. Bear this
in mind while something is under embargo, and don't sync that folder anywhere.

## Browser UI

The same steps are available as a web page:

```bash
pip install -e '.[ui]'      # once
onepost ui                  # opens http://localhost:8501 in your browser
```

The page has three tabs:

- **Send:** write or upload the post, pick the post type (plus extra or excluded
  channels), check the recipient list and the Telegram/Slack preview, tick the
  confirmation box, then press **Send**. Each channel's result appears as it goes.
- **History:** every past send with each channel's status. **Resend** finishes a send
  that didn't fully work, like `onepost resume`.
- **Check channels:** the same as `onepost check`. Posts nothing.

It uses the same `config.yaml`, `.env` and `runs/` as the CLI, with the same safeguards
(no duplicate posts, resume only to the channels that missed it). The page only listens on
this computer, so other people can't open it. Stop it with Ctrl+C in the terminal.

## When a send doesn't fully work

One channel failing never stops the others. Each destination ends in one of these states:

| Status                                | Meaning                                                         | What to do                                     |
|---------------------------------------|-----------------------------------------------------------------|------------------------------------------------|
| `sent`                                | Delivered                                                       | Nothing                                        |
| `failed`                              | Not delivered                                                   | Fix the cause, then run `onepost resume <run>` |
| `uncertain` (`UNKNOWN` in the report) | The platform didn't answer, so the post may have arrived        | Look in the channel, then see below            |
| `pending`                             | Not attempted because the send was stopped, such as with Ctrl-C | Run `onepost resume <run>`                     |

`onepost resume <run>` posts only to destinations still owed the post. It uses the text from
the original send, so editing the file afterwards has no effect. If a long post was split,
it continues from the first missing part. Its text never changes, so to correct a post, send
a new one.

For `uncertain` destinations, plain `resume` leaves them alone, so you don't post twice:

- If the post **is** in the channel, there's nothing to do, though that entry will keep
  showing as `uncertain`.
- If the post is **missing**, run `onepost resume <run> --include-uncertain`. This resends to
  *every* uncertain destination in that run, and also finishes any `failed` or `pending`
  ones. If only some were missing, send to those directly using a slightly edited copy of the
  post, or with `--to <id> --allow-duplicate`.

If you send the same text to someone who already received it, the tool refuses. Use
`--allow-duplicate` if that's what you want. This matches identical text only, so an edited
copy isn't caught.

## Adding a partner

1. Add the bot to their channel (see [Create the bots](#2-create-the-bots)).
2. Find the ID with `onepost discover <platform>`.
3. Add an entry to `config.yaml` with the right groups.
4. Run `onepost check`.

To remove a partner, delete their entry. Removing the entry doesn't remove the bot from
their channel, so do that as well.

## Writing posts

Write normal Markdown. Each platform receives its own version:

| You write             | Result      |
|-----------------------|-------------|
| `**bold**`            | Bold        |
| `*italic*`            | Italic      |
| `` `code` ``          | Inline code |
| ` ``` ` fenced blocks | Code block  |
| `[text](https://...)` | Link        |
| `- item`              | Bullet      |
| `> text`              | Quote       |
| `## Heading`          | Bold        |

Numbered lists appear as you typed them. Tables and images aren't supported, so use code
blocks for tabular data and links for images.

**Long posts** are split automatically, at paragraph breaks where possible. The limit per
message is about 4,000 characters on Telegram and 3,900 on Slack. The
dry run shows how many messages each platform will get. Parts of a split post are sent about
a second apart.

**Link previews are off** on both platforms, so a post won't expand into large cards.

**Mentions don't ping on Slack.** Writing `@channel` or `@here` won't notify
anyone there, which prevents accidental mass pings. If you need a ping, add it by hand after
posting. On Telegram, `@username` works normally.

## Command reference

| Command                                | What it does                                  | Posts anything? |
|----------------------------------------|-----------------------------------------------|-----------------|
| `onepost check`                        | Tests tokens and access to every destination  | No              |
| `onepost discover <platform>`          | Lists chats and IDs that bot can see          | No              |
| `onepost targets [--type T]`           | Lists destinations and post types             | No              |
| `onepost send FILE --type T --dry-run` | Previews recipients and formatting            | No              |
| `onepost send FILE --type T`           | Sends after confirmation                      | **Yes**         |
| `onepost resume RUN`                   | Finishes an incomplete send                   | **Yes**         |
| `onepost status [RUN]`                 | Shows recent sends, or one in detail          | No              |
| `onepost ui [--port N]`                | Opens the browser UI on this computer         | From the page   |

`send` also takes `--to`, `--exclude`, `--yes` (skip the confirmation) and
`--allow-duplicate`. `resume` also takes `--yes` and `--include-uncertain`. To use different
locations, put `--config PATH` or `--runs-dir PATH` before the command name.

`onepost` exits with `0` on full success, `1` if some destinations weren't delivered or
checks failed, and `2` if it was cancelled or refused before sending.

## Running the tests

```bash
pip install -e '.[dev,ui]'
pytest
```

The tests use fake servers and never contact a real platform.
