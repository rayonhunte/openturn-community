# Self-hosting OpenTurn

Run OpenTurn for one business on your own machine. Everything it needs is open source and runs there; no outside account is required.

## What you need

- A machine with Docker Engine 27 or newer and Docker Compose 2.30 or newer, 2 GB of memory and 5 GB of disk. The `openturn` command also needs Bash and Git.
  - **Linux:** the system OpenTurn is built for.
  - **Mac:** works with Docker Desktop. See [On a Mac](#on-a-mac).
  - **Windows and Windows Server:** works inside WSL 2, which PowerShell installs for you. See [On Windows](#on-windows).
  - Each has limits: see [Supported systems](#supported-systems).
- Ports 80 and 443 free.
- **With a domain:** a name such as `queue.example.com` whose IPv4 (A) record points to the machine, with both ports reachable from the internet. Do not add an IPv6 (AAAA) record.
- **Without a domain:** it works on your own network, but every device must trust this install's certificate once. That suits the desk, a kiosk and the waiting-room screen. **Customers' own phones will show a security warning**, so use a domain if customers join from their phones.

## Supported systems

> **Advisory.** OpenTurn is built for Linux, and its full install test passes on Ubuntu: on GitHub's Ubuntu 24.04 machines, and inside WSL 2 on Windows 11. Mac and Windows work, but with less proof behind them and with limits of their own. Read the row for your system before you rely on an install for a real business.

| System | Standing | Limits to know |
| --- | --- | --- |
| Linux, Docker Engine | **Supported.** The release check runs a full install, backup, restore and upgrade | That check has run only on Ubuntu, without a domain. Other distributions, a rented server and a real domain have not been tried. With rootless Docker every visitor can appear as one address and share one set of rate limits |
| Mac, Docker Desktop | **Works, lightly tested.** One full install and ticket run on a real Mac | Backup, restore and upgrade have not been run on a real Mac. Not tried with a domain. The Mac must not sleep. Every visitor can appear as one address and share one set of rate limits |
| Windows 11, WSL 2 | **Works, partly tested.** The install test runs with Docker Engine inside Ubuntu on WSL 2 | Runs only inside WSL 2: there is no PowerShell installer. Opening it to other devices and starting it at boot are untested. Docker Desktop and Windows 10 are untested. Through port forwarding every visitor can appear as one address and share one set of rate limits |
| Windows Server 2022 and newer, WSL 2 | **Untested.** The steps follow Windows' own documentation | Everything in the row above. Docker Desktop is not available, and a virtual machine needs nested virtualization. Try it on a spare machine first |
| Anything else | **Unsupported** | Older Windows Server, Windows containers, Podman, Kubernetes, and ARM servers have not been tried |

On every system:

- **Without a domain,** each device must trust the install's certificate by hand, and customers' own phones show a security warning.
- **One business per install.** Each install builds its images on the machine; there are no ready-made ones yet.
- **Only one copy of the app runs.** There is no failover: if the machine is off, OpenTurn is off. Backups are yours to schedule and to keep somewhere else.
- **An outside PostgreSQL** has only been checked as valid configuration, not run against a real server.
- **Email** goes through your own mail server, which only reports that it accepted a message.

If you run OpenTurn on a system marked lightly tested or untested, keep a recent backup and try a restore before you depend on it.

## What runs

| Service | Job | Database login | Internet |
| --- | --- | --- | --- |
| `proxy` | HTTPS and certificates (Caddy). The only service with open ports | none | yes |
| `web` | The app | web, accounts | no |
| `jobs` | Cleanup and sending, every minute | one per job | only with email on |
| `setup` | Applies database changes and creates the logins at each start, then exits | owner | no |
| `setup-page` | Creates the business, once. Runs only during `install`, and exits after use or an hour | owner | no |
| `db` | PostgreSQL 17 | – | no |

All of them run without root, without extra privileges and with a read-only filesystem. Data lives in two Docker volumes: `openturn_database` and `openturn_certificates`.

## Install

Get OpenTurn's files, then run the installer from the `selfhost` folder:

```bash
git clone https://github.com/rayonhunte/openturn-community openturn
cd openturn/selfhost
./openturn install
```

You can also download the ZIP from the **Code** button on [the repository's page](https://github.com/rayonhunte/openturn-community) and unpack it. On a Mac or on Windows, read that system's section first.

It asks how people will reach OpenTurn, writes `settings.env` with generated secrets, starts everything and prints a link. Open the link within an hour (it works once), describe your business and choose your password. Have an authenticator app ready: administrators need one.

Without questions:

```bash
./openturn install --domain queue.example.com
./openturn install --local 192.168.1.20
```

`--local` alone limits OpenTurn to the machine itself. Use `--https-port` and `--http-port` with `--local` if 443 or 80 is taken. Running `install` again is safe: it keeps your settings and data, and prints a new link only while there is no business yet.

The setup page can be left out too: `./openturn create-business FILE` takes the business from a file and prints the administrator's link. [Setting up with an AI agent](agent-setup.md) has the file's form and works by hand as well.

Keep a private copy of `settings.env`. Its keys cannot be replaced.

Enter the services and bays you start with. An administrator can add, rename, pause and remove them later on the Configuration screen, up to 8 services and 6 bays. To allow more, raise the limits on the same screen: up to 50 services and 30 bays.

### Trusting the certificate without a domain

```bash
./openturn certificate
```

This saves `openturn-root.crt` and prints the command that trusts it on the machine you are on. Every other device that opens OpenTurn needs the file too: copy it there and trust it once, then close the browser and open it again.

The file is valid only for certificates made by this install, but whoever controls this machine could use it to impersonate any site to those devices. Trust it only on your own devices, and never install one you were sent.

| Device | Trust it | Remove it later |
| --- | --- | --- |
| Mac | `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain openturn-root.crt` | Open **Keychain Access**, choose **System**, and delete the certificate whose name starts with "Caddy Local Authority" |
| Windows | In PowerShell opened as administrator: `Import-Certificate -FilePath .\openturn-root.crt -CertStoreLocation Cert:\LocalMachine\Root`. It prints the certificate's thumbprint: note it | List them with `Get-ChildItem Cert:\LocalMachine\Root \| Where-Object Subject -like '*Caddy Local Authority*'`, then remove only yours: `Remove-Item Cert:\LocalMachine\Root\THUMBPRINT`. Other software can have certificates with a similar name |
| Debian, Ubuntu | `sudo cp openturn-root.crt /usr/local/share/ca-certificates/openturn-root.crt && sudo update-ca-certificates` | `sudo rm /usr/local/share/ca-certificates/openturn-root.crt && sudo update-ca-certificates --fresh` |
| Fedora, RHEL | `sudo cp openturn-root.crt /etc/pki/ca-trust/source/anchors/ && sudo update-ca-trust` | `sudo rm /etc/pki/ca-trust/source/anchors/openturn-root.crt && sudo update-ca-trust` |
| iPhone, iPad | Send the file to the device and open it. Install it under **Settings › Profile Downloaded**, then switch it on under **Settings › General › About › Certificate Trust Settings** | **Settings › General › VPN & Device Management**, remove the profile |
| Android | **Settings › Security › Encryption & credentials › Install a certificate › CA certificate**. The names differ a little between makers | The same screen, under **Trusted credentials › User** |

- Firefox keeps its own list on every system, and so does Chrome on Linux. Import the file under the browser's certificate settings, as an authority that identifies websites.
- We have not run these commands against a real install. They are each system's standard way. In the one Mac trial the file was trusted by hand instead, in **Keychain Access** under **System**.
- Each install makes its own certificate. If you delete the `openturn_certificates` volume, devices must trust the new one.

## On a Mac

Tried once, on macOS with Docker 29 and Compose 5, without a domain: install, the setup page, an administrator with an authenticator, and a ticket from waiting to completed. The other commands, such as backup, restore and upgrade, have only been run under the Mac's version of Bash with a stand-in for Docker. Treat a Mac as fine for trying OpenTurn and for a small shop, and less proven than Linux.

1. Install and start [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/). Docker Desktop is what was tried; another Docker that meets the versions above should work but has not been tried. The Mac's own Bash is enough.
2. Open **Terminal**. If `git` is missing, macOS offers to install it the first time you type it.
3. Follow [Install](#install). During the build, macOS may show a "Data Access Blocked" notice about Terminal. In our trial the build carried on and finished; we have not found what triggers it.
4. Without a domain, run `./openturn certificate` and then the command it prints. It asks for your Mac password.

Things that differ on a Mac:

- **Address for other devices:** `ipconfig getifaddr en0` prints the Mac's address on your network. Give it to the installer, or pass it as `./openturn install --local ADDRESS`. If macOS asks whether Docker may accept incoming connections, allow it.
- **Sleep:** a sleeping Mac serves nobody. Turn off sleep while plugged in under **System Settings**, and set Docker Desktop to start when you sign in.
- **Limits:** with Docker Desktop every visitor can appear as one address, and then they share one set of rate limits.
- **Removing everything:** `./openturn stop`, then from the `selfhost` folder `docker compose --env-file settings.env down --volumes` deletes the data, and `docker image rm openturn-web:local openturn-operator:local openturn-proxy:local` the images. Remove the certificate as in the table above.

## On Windows

OpenTurn's services are Linux containers and its command is a Bash script, so on Windows both run inside WSL 2, the Linux system built into Windows. You start it all from PowerShell. This is written for Windows Server 2022 and newer, and for Windows 10 and 11.

**What has been tried:** OpenTurn's own install test runs this way, with Docker Engine inside Ubuntu on WSL 2, on Windows 11. Close variants of the PowerShell command in step 4 and of the address lookup in step 5 were run there too. **Not tried by us:** Windows Server itself, Windows 10, Docker Desktop, the port forwarding and firewall rule in step 5, and starting at boot in step 6. Those use Windows' own documented commands.

1. **Install WSL 2.** In PowerShell opened as administrator:

   ```powershell
   wsl --install -d Ubuntu
   ```

   Restart when asked, then open **Ubuntu** from the Start menu and choose a user name and password. On a virtual machine, the host must allow nested virtualization. Docker Desktop is not supported on Windows Server, so the next step installs Docker Engine inside Ubuntu instead. On Windows 10 or 11 you may use Docker Desktop with its WSL integration and skip step 2.

2. **Install Docker inside Ubuntu.** In the Ubuntu window:

   ```bash
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER
   ```

   The first line downloads Docker's own install script and runs it as administrator. To see every step instead, follow Docker's instructions for installing Docker Engine on Ubuntu by hand.

   Close the Ubuntu window and open it again. `docker compose version` should now print a version. Anyone in the `docker` group can do anything on that Ubuntu system, so add only people you would trust as its administrator.

3. **Install OpenTurn** as in [Install](#install), in the Ubuntu window. Keep the files in your Ubuntu home folder, not under `/mnt/c`: by default Windows folders do not keep `settings.env` private, and they are much slower.

4. **Run commands from PowerShell** when you prefer it:

   ```powershell
   wsl -d Ubuntu --cd ~/openturn/selfhost ./openturn status
   ```

5. **Let other devices reach it.** WSL 2 has its own network address, so Windows must pass the two ports on. In PowerShell opened as administrator:

   ```powershell
   $address = (wsl -d Ubuntu hostname -I).Trim().Split()[0]
   netsh interface portproxy add v4tov4 listenport=443 listenaddress=0.0.0.0 connectport=443 connectaddress=$address
   netsh interface portproxy add v4tov4 listenport=80 listenaddress=0.0.0.0 connectport=80 connectaddress=$address
   New-NetFirewallRule -DisplayName "OpenTurn" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow -Profile Private,Domain
   ```

   The rule opens the two ports only on networks Windows treats as private or as your organization's. On a network marked public, such as a guest or café network, they stay closed. If the machine faces the internet directly with a domain, its network is public to Windows: add `Public` to the list on purpose, knowing that it opens the ports to everyone.

   The address can change when Windows restarts. Then remove the two old rules and run the first three lines again:

   ```powershell
   netsh interface portproxy delete v4tov4 listenport=443 listenaddress=0.0.0.0
   netsh interface portproxy delete v4tov4 listenport=80 listenaddress=0.0.0.0
   ```

   Do not use `netsh interface portproxy reset`: it removes every forwarding rule on the machine, not only these. Give the installer the Windows machine's own address or domain, not the WSL one. Docker Desktop passes ports on by itself, so there the forwarding should not be needed, only the firewall rule; we have not tried it.

6. **Keep it running.** WSL stops when nothing uses it, and does not start with Windows. We have not tried this step.

   First check, in the Ubuntu window, that Ubuntu starts its own services: `ps -p 1 -o comm=` must print `systemd`. If it does not, add these two lines to `/etc/wsl.conf` with `sudo nano /etc/wsl.conf`, then run `wsl --shutdown` in PowerShell and open Ubuntu again:

   ```
   [boot]
   systemd=true
   ```

   Then create a task that starts WSL at boot, in PowerShell opened as administrator. Windows asks for the account's password in its own window:

   ```powershell
   $action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument "-d Ubuntu --exec sleep infinity"
   $trigger = New-ScheduledTaskTrigger -AtStartup
   $account = Get-Credential -UserName $env:UserName -Message "Windows account that runs OpenTurn"
   Register-ScheduledTask -TaskName "OpenTurn" -Action $action -Trigger $trigger -User $account.UserName -Password $account.GetNetworkCredential().Password -RunLevel Highest
   ```

   With `systemd` on, Docker starts inside Ubuntu and brings OpenTurn's services back. **Restart Windows once and check** with the command in step 4 before you rely on it. The task stops working if that account's password changes or the account is locked.

7. **Without a domain,** run `./openturn certificate` in Ubuntu. It prints the PowerShell command that trusts the certificate on this Windows machine.

Things that differ on Windows:

- **Limits:** through the port forwarding every visitor can appear as one address, and then they share one set of rate limits.
- **Backups** are saved inside Ubuntu. Copy them to a Windows drive from the Ubuntu window, for example `cp backups/NAME.tar /mnt/d/`, and from there off the machine.
- **The nightly backup** line in [Backup, restore and upgrade](#backup-restore-and-upgrade) goes in Ubuntu's `crontab -e`.

## Day to day

| Command | Use |
| --- | --- |
| `./openturn status` | Is everything running? |
| `./openturn doctor` | Find problems, with a fix for each, and say how old the last backup is. `--json` gives the same to a program |
| `./openturn logs [SERVICE]` | Recent messages |
| `./openturn staff add EMAIL staff` | Add someone, the same as the **Team** tab in the app; prints a link that sets their password once, for 24 hours. Use `admin` for an administrator |
| `./openturn staff list` | Everyone who can sign in |
| `./openturn staff role`, `reset-password`, `reset-two-step`, `disable`, `enable` | [What each one does](accounts.md) |
| `./openturn stop`, `./openturn start` | Stopping keeps all data. `start` also applies changes to `settings.env` |

`docker compose down --volumes` deletes everything, including the database.

## Your name and colour

Your pages carry your business's name, not OpenTurn's: the staff sign-in page and workspace, the page customers join from, the waiting-room board, the browser tab and the entry in an authenticator app. "Powered by OpenTurn" sits beneath it in small letters.

An administrator changes both under **Configuration**, **Name and colour**:

- **Name:** up to 100 characters. Customer emails use it too.
- **Colour:** one colour for buttons, outlines and highlights. White text has to stay readable on it, so a colour that is too light is refused. **Use the default colour** puts OpenTurn's green back.

What does not change:

- The line "OpenTurn by HunteInvest" stays at the foot of every page. The license asks every copy to keep it; see `NOTICE`.
- There is one colour, not a full theme. A logo of your own, other fonts and a dark mode are not there.

## AI agents

An agent that can run commands on this machine can [install OpenTurn and create the business](agent-setup.md); you still choose your own password.

An administrator can give an AI agent a key that reads the queue, waits, bays, today's totals and settings, from the **Agents** tab. You can also let a key change services, bays and hours, or add and turn off staff; a key only reads unless you choose that. It is off until you make a key. [How to connect one, and when a key stops](accounts.md#keys-for-ai-agents). An agent that runs outside your network can only connect if your address can be reached from there. An assistant on a phone can [connect by signing in](accounts.md#apps-that-sign-in) instead, if the internet can reach your address on port 443 with a public certificate.

## Language

The pages, the emails to customers and the consent notices are in English unless you choose another language. Set `OPENTURN_LANGUAGE` in `settings.env` to a language code, then run `./openturn start`.

- **`es`, Spanish:** a draft. It was not written or checked by a native speaker or a lawyer. Have a Spanish speaker read it, the consent notices and the privacy summary above all, before you rely on it.
- **One language per install.** Every customer and member of staff sees the same one.

What stays in English: what you read as the person running the install (the `./openturn` commands, startup errors and logs), holiday names in the calendar, and the license notice at the foot of each page.

To add a language or change the wording:

- Copy `languages/es.json` to a file named after the language code, such as `languages/fr.json` or `languages/pt-BR.json` (a country in capitals), and translate the text to the right of each colon. Leave the names on the left, and anything in curly braces such as `{time}`, exactly as they are.
- Set `OPENTURN_LANGUAGE` to that code and run `./openturn start`.
- A file that cannot be used stops the start, and `./openturn logs web` says why: one that is not valid JSON, one that holds anything other than text by name, or a `server` entry whose name or curly-brace parts differ from the ones in `languages/es.json`.
- A `pages` entry whose name or parts differ, or that is left empty, does not stop the start: all the pages stay in English until it is fixed, and the browser's console names the entry.
- Anything you leave out stays in English.
- Keep a copy of your file outside the OpenTurn folder: an upgrade replaces the folder's files.

A customer who agreed to a consent notice in your language has it recorded under a version made from that wording, so changing the notice's text starts a new version.

## How long tickets are kept

Finished and cancelled tickets are deleted for good after 90 days. To change that, set `OPENTURN_TICKET_RETENTION_DAYS` in `settings.env` to a number from 2 to 3650, then run `./openturn start`. Your customers see the number on the **Retention policy** page.

- Open tickets and upcoming bookings are never deleted. Up to 500 can be open at once; there is no limit on the total.
- A customer's email address is deleted two days after their visit ends or is cancelled.
- The staff screen shows open tickets and those finished in the last two days.
- Deleted tickets remain in backups made before. **If you need older tickets, raise the number before you upgrade or start.**

## Your customers' data is your responsibility

OpenTurn runs on your machine. Your customers' tickets, bookings and email addresses stay there, and HunteInvest receives none of them. That makes your business the one responsible for that data under the privacy law where you operate.

- **The built-in wording is a starting point, not legal advice.** The **Retention policy** page and the notice shown when a customer adds an email address describe what the software does. Whether that is enough where you operate is for you to check.
- **Tell customers how to reach you.** Set `OPENTURN_PRIVACY_CONTACT` in `settings.env` to one line, such as an email address, a phone number or the address of your own privacy policy, then run `./openturn start`. The Retention policy page shows it. Do not use `$`, or `#` after a space: the line would be changed or cut short. Without it, the page tells customers to ask your staff.
- **Requests from customers come to you.** Staff can cancel a ticket. Only the customer can remove their email address early, from their ticket page or the link in every email; otherwise it is deleted two days after the visit ends or is cancelled. Finished tickets are deleted after the number of days above.
- **Backups hold customer data too.** Keep them as safe as the install, and decide how long you keep them.

## Backup, restore and upgrade

| Command | What it does |
| --- | --- |
| `./openturn backup [FILE]` | Saves the database, settings, secret keys and certificates to one file, while OpenTurn keeps running |
| `./openturn restore FILE` | Replaces everything on this install with the backup. On a new machine, copy OpenTurn's files there first; `install` is not needed |
| `./openturn upgrade` | After you get a newer version's files: backs up, builds, migrates and starts. If the new version does not start, it prints how to go back |

**A backup holds customer data and every secret key.** Keep copies off this machine, somewhere private. Without the keys, a copy of the database alone cannot bring back staff authenticators.

To back up every night at 02:30, run `crontab -e` and add this line with your own path:

```
30 2 * * * /path/to/openturn/selfhost/openturn backup
```

Files collect in `selfhost/backups`; nothing deletes old ones. Deleted customer data stays in backups made before the deletion, so decide how long you keep them.

- A restore first reads the whole backup into a separate database. If that fails, your data is not changed. It also saves the current data first, unless you add `--discard-current`.
- A restore brings back the moment of the backup, including staff you removed since. Check `./openturn staff list`.
- After a restore everyone signs in again, every agent key is cancelled, and email to customers is off so that old messages are not sent twice. Turn it on with `./openturn email on`.
- To move to another address, restore, change the address in `settings.env`, then run `./openturn start`.
- With your own PostgreSQL, use that server's backups and keep a copy of `settings.env` and of any `OPENTURN_SMTP_CA_FILE`. Then upgrade with `./openturn upgrade --no-backup`.

## Email to customers

Optional. It works with any mail server that accepts SMTP: your provider's, or your own. Without it everything else works, and the staff screen says email is switched off.

1. Fill in the email section of `settings.env`, then run `./openturn start`.
2. `./openturn email test YOUR_ADDRESS`, and check that it arrives.
3. `./openturn email on`. Customers can then add an address on their ticket page, after reading what it is used for. `./openturn email off` stops it.

- The connection must be encrypted with a valid certificate. The one exception is a mail server on your own private network, and then no password is sent.
- If your mail server's certificate comes from your own authority, set `OPENTURN_SMTP_CA_FILE`. Backups include that file. If it is missing after a restore, it is put beside `settings.env` and the setting is updated.
- Every email carries a link that stops updates and deletes the address.
- A mail server only says that it accepted a message. Staff see "sent", never "delivered", and a later bounce goes to your sender address.
- Setting a mail server gives `jobs`, and nothing else, outbound network access.

## Using your own PostgreSQL

The server must be PostgreSQL 17 on port 5432 with a TLS certificate matching its host name. The owner login needs to be a superuser, or to have `CREATEROLE` and `BYPASSRLS` and own the database. Connections without verified TLS are refused.

Run `./openturn install --settings-only`, fill in the last section of `settings.env` and the owner password, then run `./openturn install`.

To reach your server, `web`, `jobs`, `setup` and `setup-page` then get outbound network access, so the "Internet" column above no longer holds. If you need that limit, enforce it with a firewall on the machine.

## Safety details

- The app accepts requests only from the proxy container's address, and takes the visitor's address only from a header the proxy always overwrites. A visitor cannot choose the address their rate limits are counted under. One IPv6 network counts as one visitor.
- On Docker Desktop and rootless Docker every visitor can appear to come from one address, so they share one set of limits.
- The `self-hosted` profile refuses to start without secure sign-in, PostgreSQL, an `https://` address and the proxy address. Unencrypted database connections are allowed only to the bundled `db` service on its internal network.
- The setup page needs the one-time code in the link, which is never sent in a page address, and refuses to work once a business exists.
- `/welcome`, `/privacy` and `/waitlist` describe HunteInvest's own site and do not exist here. You are responsible for your own privacy notice.

## Not there yet

- Ready-made images: the first install and each upgrade build on your machine.
