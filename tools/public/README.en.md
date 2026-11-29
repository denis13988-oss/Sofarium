<div align="center">

# 🎮 GameMaster

**A PC that is comfortable to use from the couch.**
Your phone becomes a remote, and your monitor or TV becomes a game screen made for a gamepad.

<img src="docs/en/hero.jpg" alt="GameMaster on a monitor and the phone app" width="900">

[![Download](https://img.shields.io/badge/Download-GameMaster-1a9fff?style=for-the-badge)](https://github.com/denis13988-oss/GameMaster-MultimediaCombine/releases/latest)
&nbsp;![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0b2a4d?style=for-the-badge)
&nbsp;![Android](https://img.shields.io/badge/Android-7%2B-0c3a14?style=for-the-badge)
&nbsp;[![MIT](https://img.shields.io/badge/license-MIT-4b2a8a?style=for-the-badge)](LICENSE)

[Русский](README.md) · [Українська](README.uk.md) · **English**

</div>

## What it is for

Your PC is connected to a TV or stands across from the couch, and you don't feel like getting up for the keyboard and mouse.

| | |
|---|---|
| 📱 **Phone remote** | Touchpad, keyboard, voice typing, volume, video and power control. Over Wi-Fi or a cable |
| 🛋️ **Couch screen** | A large menu made for a gamepad: Steam and Xbox games, YouTube, Spotify and any website you add |
| 🎧 **Sound on the phone** | Play on the TV and listen through headphones plugged into your phone |

The interface is available in English, Ukrainian and Russian and follows your system language. Free, no ads, no sign-up, no subscription. The code is open, so you can look inside and change anything.

## What to download

Open the **[latest release](https://github.com/denis13988-oss/GameMaster-MultimediaCombine/releases/latest)** and look under **Assets**.

| File | Who needs it |
|---|---|
| 💻 **`GameMaster-Setup.exe`** | **You.** The installer for your Windows PC |
| 📱 **`GameMaster.apk`** | **You.** The app for your Android phone |
| `update.zip`, `update-full.zip`, `update.json`, `update.json.sig` | Nobody. The program downloads these itself to update |
| `Source code` | Developers |

## Install in 3 minutes

**1. PC.** Run `GameMaster-Setup.exe`. Windows may show a blue "Windows protected your PC" window, because the program has no paid Microsoft signature. Click **More info → Run anyway**. Answer Yes to the network access question, otherwise the phone will not find the PC. Nothing else needs to be installed.

**2. Phone.** Open `GameMaster.apk` and allow installing from this source. The phone and the PC must be on the same Wi-Fi network.

**3. Pair.** Open the app, and it finds the PC by itself. Enter the PIN shown on the PC in **GameMaster → ⚙ Settings → Phone**. You only do this once per PC.

## Features

### 🛋️ Couch screen

<img src="docs/en/pc_games.jpg" alt="Home screen with tiles and recent games" width="860">

Opens from a shortcut, from the phone, or when you pick up the gamepad. Recent Steam and Xbox games appear automatically. In a game, **LB + RB + Start** opens a menu: go back, control music, close the game.

### 🧩 Your own panel

<img src="docs/en/pc_tiles.jpg" alt="Panel editor" width="860">

Hide tiles, change their order and add **any website**. It opens full screen and works with the gamepad. You can edit the panel on the PC or on the phone.

### 📱 Remote

<p align="center">
<img src="docs/en/ph_home.png" alt="Home" width="190">&nbsp;
<img src="docs/en/ph_remote.png" alt="Touchpad" width="190">&nbsp;
<img src="docs/en/ph_keyboard.png" alt="Keyboard" width="190">&nbsp;
<img src="docs/en/ph_media.png" alt="Media" width="190">&nbsp;
<img src="docs/en/ph_tiles.png" alt="Panel" width="190">
</p>

- **Touchpad** with two-finger scrolling, dragging and mouse buttons
- **Keyboard and voice typing**: words appear on the PC at once, and you can hold the delete key
- **Video and music**: pause, seek, next track, full screen
- **PC**: volume, sound output, sleep, shut down, switch displays, close a frozen game
- **Cable**: with USB debugging or USB tethering on, the remote and sound go over the cable

### ⚙️ For games

<img src="docs/en/pc_settings.jpg" alt="Settings" width="860">

- **All for the game**: other programs are paused during a game and give it their memory
- **HDR in games**: turns on when a game starts and off afterwards
- **Mouse won't interrupt the gamepad**: accidental mouse movement doesn't switch the game to the keyboard
- **Sound on the phone** with automatic latency
- FPS counter, your own wallpaper, several styles, hints for Xbox, PlayStation and Steam controllers

<img src="docs/en/pc_guide.jpg" alt="Controller choice" width="860">

## Questions

<details><summary><b>The phone doesn't find the PC</b></summary>

Check that GameMaster is running on the PC and that the phone is on the same Wi-Fi (not a guest network, no VPN). If it doesn't help, run the installer again and allow network access. You can also type the address: it is shown in **⚙ Settings → Phone**.
</details>

<details><summary><b>The cursor stutters or the sound crackles</b></summary>

Usually it is 2.4 GHz Wi-Fi: use a 5 GHz network or a cable. For sound, try **Settings → Latency → Stable 120**.
</details>

<details><summary><b>Is it safe?</b></summary>

- Only a phone with the right PIN can control the PC, and guessing the PIN is blocked.
- The PC answers only devices on its own network, and requests from other websites are rejected.
- Updates are signed: a replaced file will not install.
- **Important:** traffic between the phone and the PC is **not encrypted**. Use it at home, and don't type passwords from the remote on someone else's Wi-Fi.

To report a vulnerability, see [SECURITY.md](SECURITY.md).
</details>

<details><summary><b>What does it send to the internet?</b></summary>

No statistics and no accounts. The program contacts GitHub (to check for updates) and Steam (for game art and news). You can turn auto-update off in **⚙ Settings → Updates**. Websites on the panel open in a browser as usual.
</details>

<details><summary><b>iPhone, macOS, Linux?</b></summary>

The PC part is for Windows only and the app is for Android only. On an iPhone you can open the remote in a browser at the PC address with `:5050` added; sound and auto-discovery don't work there. This was not tested on an iPhone.
</details>

## Change it

The code is under the [MIT license](LICENSE): change it, share it, build your own product on it, even a commercial one. Just keep the license text.

```powershell
git clone https://github.com/denis13988-oss/GameMaster-MultimediaCombine.git
cd GameMaster-MultimediaCombine
py -3.11 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py
```

Then open `http://localhost:5050/couch`. See [CONTRIBUTING.md](CONTRIBUTING.md) (in Russian) for the code layout and builds. Ideas and bugs go to [Issues](https://github.com/denis13988-oss/GameMaster-MultimediaCombine/issues).

---

<sub>Games in the screenshots are fictional. Steam, Xbox, YouTube, Spotify, PlayStation and other names and logos belong to their owners; this project is not affiliated with or endorsed by them. Websites on the panel are responsible for their own content. Libraries used are listed in <a href="THIRD_PARTY.md">THIRD_PARTY.md</a>.</sub>
