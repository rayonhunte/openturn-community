# Changes

The newest version comes first. Upgrading is described in the [self-hosting guide](docs/self-hosting.md#backup-restore-and-upgrade).

## 0.2.0

AI agents can now work with OpenTurn, if you let them. All of this is off until an administrator turns it on.

- **Agent keys:** make a key on the new **Agents** tab, and an agent can read the queue, waits, bays, today's totals and settings. A key can also be made to change services, bays and hours, or to add and turn off staff. It never sees a customer's email address and never touches an administrator. Every change is listed on that tab.
- **Apps that sign in:** an app that cannot hold a key, such as an assistant on a phone, can ask an administrator to approve it. This needs an address the internet can reach. It has not been tried with a real phone app yet.
- **Setup from a file:** `./openturn create-business FILE` creates the business and its first administrator, and a new guide helps an agent do the whole install.
- **Health:** `./openturn doctor` says how old your last backup is, and `--json` gives its findings to a program.

Upgrading updates the database, so keep the backup that `./openturn upgrade` makes. Restoring a backup, or `sign-out-all`, cancels every agent key.

This list is new too. Each version now gets its release page on GitHub by itself.

## 0.1.3

The self-hosting guide says where the full install test has passed on Linux, and what nobody has tried yet.

## 0.1.2

The issue forms work again. The install guide has the real address and says what you need first. The security and API pages describe email and time zones correctly, and link to private reporting. The checks now run on every release.

## 0.1.1

Unencrypted mail now reaches a server whose name leads to more than one private address. The README has a tour, pictures and a clearer start. The tests suit smaller machines, and a failed run says which backend test failed and where.

## 0.1.0

A queue and appointment system you run yourself. First public release: work in progress.
