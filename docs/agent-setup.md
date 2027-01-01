# Setting up OpenTurn with an AI agent

This guide is for an AI agent that can run commands on the machine OpenTurn will run on, and for the person it works for. It goes from an empty machine to a running business. To do it by hand, follow [Self-hosting](self-hosting.md#install).

It covers setup and health only. Once OpenTurn runs, an agent can read the business and change its settings from elsewhere with [a key](accounts.md#keys-for-ai-agents).

## What stays with a person

- **Choosing the password and setting up two-step sign-in.** The agent never sets or sees either. It does see the one-time link, so the owner should open it straight away.
- **Pointing the domain at the machine and installing Docker,** unless the agent can do those too.
- **Restoring a backup, upgrading and changing `settings.env`.** Do these only when the owner asks for that exact step.

Never put `settings.env`, a backup file or the one-time link in a chat, a ticket or a repository. Give the link to the administrator only.

## 1. Install

Check [what you need](self-hosting.md#what-you-need) first. Ask the owner how people will reach OpenTurn: a domain, or an address on their own network. Then:

```bash
git clone https://github.com/rayonhunte/openturn-community openturn
cd openturn/selfhost
./openturn install --domain queue.example.com
```

Without a domain, use `./openturn install --local 192.168.1.20`. The first install takes a few minutes and asks nothing when it is given an address. It prints a link to a setup page; the next step takes its place, so leave that link alone.

## 2. Ask about the business

Ask the owner for each of these. Do not make up an answer.

- The name customers will see, and the time zone.
- The days and hours the business is usually open, and any dates that are closed or have other hours.
- Each service, and about how many minutes it takes.
- Each bay: a desk, chair or place where one customer is served at a time.
- The email address of the first administrator.

## 3. Create the business

Write the answers to a file outside the OpenTurn folder, such as `business.json`:

```json
{
  "name": "Corner Barbers",
  "administrator": "owner@example.com",
  "timeZone": "America/Toronto",
  "openDays": ["Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
  "opens": "09:00",
  "closes": "17:30",
  "changedDates": [
    {"date": "2027-12-25", "closed": true, "reason": "Christmas"},
    {"date": "2027-12-24", "closed": false, "opens": "09:00", "closes": "13:00"}
  ],
  "services": [
    {"name": "Haircut", "minutes": 30, "description": "Wash and cut."},
    {"name": "Beard trim", "minutes": 15}
  ],
  "bays": [{"name": "Chair 1"}, {"name": "Chair 2", "open": false}]
}
```

| Field | Rule |
| --- | --- |
| `name` | 1 to 100 characters |
| `timeZone` | A name such as `America/Toronto`, not an offset |
| `openDays` | English day names |
| `opens`, `closes` | 24-hour times on the same day; `24:00` is midnight at the end of it |
| `changedDates` | Optional. A date that is not closed needs `opens` and `closes` |
| `services` | 1 to 8. `minutes` is 5 to 120 and has to fit in the opening hours. Optional: `description`, and `offered`, which is `true` unless you say otherwise |
| `bays` | 1 to 6. `open` is `true` unless you say otherwise |

An administrator can raise the limits of 8 and 6 later, and change everything else here.

Show the owner the file, then run:

```bash
./openturn create-business business.json --json
```

It creates the business and its administrator together, or neither. Give `-` in place of the file to send it on standard input.

- **It worked:** `{"ok": true, "business": …, "administrator": …, "link": …, "expiresAt": …}`. Give the link to the administrator now. It sets their password, works once and ends after 24 hours. They then sign in and set up an authenticator app.
- **It did not:** `{"ok": false, "error": …}`, with exit status 1. When the file is at fault, `problems` lists each `field` and what is wrong with it. Nothing was created, so correct the file and run it again.
- **The answer got lost:** run it again. If it says there already is a business, `./openturn staff reset-password EMAIL` prints a new link for the administrator.

Without `--json` it answers in sentences.

## 4. Check that it works

```bash
./openturn doctor --json
```

`ok` is `true` when there are no problems, and the exit status is then 0. `checks` lists what was looked at:

```json
{"ok": false, "checks": [
  {"check": "docker", "status": "ok", "message": "Docker and Docker Compose"},
  {"check": "domain", "status": "problem", "message": "queue.example.com does not point anywhere",
   "fix": "add an A record for queue.example.com with this machine's public IPv4 address"},
  {"check": "backup", "status": "note", "message": "No backup has been recorded; to make one: ./openturn backup"}]}
```

- `status` is `ok`, `problem` or `note`. Only a problem has a `fix`, and only a problem makes `ok` false. A `note` is worth telling the owner.
- `check` keeps its name when the wording changes, so go by that. One name can appear more than once, and a check that does not apply is left out.
- If the checks could not run at all, such as when Docker is missing, the answer is `{"ok": false, "error": …}`.

The names are `docker`, `restore`, `settings-private`, `settings-complete`, `mail-certificate`, `address`, `database-prepared`, `database`, `db`, `web`, `jobs`, `proxy`, `domain`, `domain-ipv6`, `app`, `certificate`, `clock`, `backup` and `mail`.

Some fixes change the owner's domain, firewall or settings. Say what you want to do and let them decide.

## 5. Hand over

Tell the owner:

- The address, and that the administrator has to open the link within 24 hours.
- Without a domain, that each device has to [trust the certificate](self-hosting.md#trusting-the-certificate-without-a-domain) once.
- To keep a private copy of `settings.env`, and to [back up](self-hosting.md#backup-restore-and-upgrade) regularly. `doctor` says how old the last backup is.
