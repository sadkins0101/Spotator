# Spotator (Spot Rotator)

**Click a spot in AetherSDR. See where it is. Turn your antenna to it.**

Spotator is a small desktop app that sits beside [AetherSDR](https://github.com/aethersdr/AetherSDR). When you click a DX spot on AetherSDR's panadapter, Spotator looks the station up, draws the great-circle path from your station on a map centred on you, and turns your rotator to the heading, at the press of a button or a hotkey, or straight away if you ask it to.

![Spotator's main window: a spot turned to after a beam sweep, with cluster and RBN spots on the map](docs/screenshot.png)

## What's new in 0.1.1

- **Beam sweep** ([more](#beam-sweep)). **Rotator → Beam Sweep…** turns the antenna across a sector, around a spot's reported heading or the antenna's, or a full circle, while reading a slice's S-meter from AetherSDR. It plots signal against heading, finds the best heading and the −3 dB beamwidth, and says how much better that is than where it started, such as **+3.4 dB at 258°**. **Deep sweep** is for CW and contest stations that come and go; **Sweep each clicked spot** sweeps around every spot you click. Sweeps are planned around the rotator's end stops.
- **Turn offset** ([more](#turn-offset)). When sweeps from several directions agree that the beam is best a fixed amount off the reported heading, Spotator offers to add that offset to every turn, and later sweeps check that it still holds. It's Spotator's own setting (Settings → Turning); the controller's settings are never changed.
- **Cluster and RBN spots on the map** ([more](#cluster-and-rbn-spots-on-the-map)). Spots from a DX cluster and the Reverse Beacon Network, placed by callbook or by country. Click a mark to look it up and turn to it, like a spot clicked in AetherSDR; with **Map clicks tune AetherSDR** ticked, it tunes AetherSDR too. **Only the active band's spots** ([more](#only-the-active-bands-spots)) keeps the map to the band you're on, and follows you when you change band.
- **Spot sources.** Cluster and RBN tabs like AetherSDR's SpotHub: a list of public servers (marking the clusters that carry RBN), a console, Auto-Connect, and **Copy from AetherSDR**. The **Spots: Cluster, RBN** lights in the main window show whether each is live (green), waiting (amber) or off (red); click one to open its tab.
- **Saved lookups.** Callbook answers are kept on this computer (30 days unless you set otherwise), so each call goes to QRZ or HamQTH once.
- **Main window.** Rotator, Spot and Last 30 spots cards; the map opens at Country+.
- **Install and run.** Install with uv, with steps to update and uninstall; `spotator --help` and `spotator --version`.

## What it does

1. **Hears the click.** When you click a spot's label on the panadapter, AetherSDR tells its TCI clients. Spotator listens. The one command it ever sends AetherSDR is a tune, when you click a spot on Spotator's own map with **Map clicks tune AetherSDR** ticked (off by default; see [Cluster and RBN spots on the map](#cluster-and-rbn-spots-on-the-map)).
2. **Looks the station up** on QRZ.com (XML subscription), falling back to HamQTH (free). It shows the call, frequency, name and location.
3. **Works out the heading,** short path and long path, with distances, and draws it on an azimuthal-equidistant map: every straight line from the centre is a true beam heading.
4. **Turns the rotator** when you press **Turn**, press the Turn hotkey, double-click a spot in the history, or, with *Turn automatically* on, as soon as the click resolves.
5. **Shows the band's activity,** if you like: spots from a DX cluster and the Reverse Beacon Network, on the same map. See [Cluster and RBN spots on the map](#cluster-and-rbn-spots-on-the-map).
6. **Sweeps the beam** on request: turns across a sector or a full circle while reading a slice's S-meter from AetherSDR, plots signal against heading, and finds the best heading ([Beam sweep](#beam-sweep)).

**It never guesses.** If a lookup gives only a country or state centre, or the location of someone else's home record, Spotator shows why, clears the heading, and nothing turns. You can always type a heading yourself.

## Rotators

Spotator talks **Yaesu GS-232A over TCP**: `C` to read the heading, `Maaa` to turn, `S` to stop.

| Rotator | Status |
|---|---|
| microHAM ARCO (firmware 4.2.B) | Tested on a real one: turns, beam sweeps, and the ARCO's own screen over VNC. |
| Other GS-232A controllers on the network | Should work; not yet a selectable model. Contributions welcome. |
| Hamlib `rotctld` | Under consideration: it would cover most rotators Hamlib supports. |

Adding a GS-232A controller is one entry in [`spotator/rotators.py`](spotator/rotators.py).

## Requirements

- AetherSDR 26.6.1 or newer (the first release that reports spot clicks over TCI), with its TCI server on. 26.7.4 or newer also tells Spotator which slice is focused, for the beam sweep, tuning from the map and the active band's spots; with older versions you pick the beam sweep's slice yourself, and the other two go by the slice of your last spot click.
- Python 3.11 or newer, on macOS, Windows or Linux. The install below downloads a suitable Python if you don't have one; the one built into macOS is too old.
- A QRZ.com XML subscription, or a free HamQTH account, for lookups.
- A rotator controller reachable over the network (see above).

## Install

Spotator installs from a terminal, using [uv](https://docs.astral.sh/uv/), a free installer for Python programs. uv downloads a suitable Python if you need one, and keeps Spotator and its parts separate from anything else on your computer.

**1. Get uv** (skip this if you have it). On a Mac or Linux:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then close that terminal and open a new one.

**2. Install Spotator** (the download is a little over 100 MB, nearly all of it Qt):

```sh
uv tool install --reinstall "spotator @ https://github.com/sadkins0101/Spotator/archive/refs/heads/main.zip"
```

**3. Start it:**

```sh
spotator
```

On a Mac or Linux, leave that terminal open: closing it closes Spotator. If the terminal can't find `spotator`, run `uv tool update-shell` and open a new one.

**On Linux**, Qt also needs `libxcb-cursor0` (on Debian or Ubuntu, `sudo apt install libxcb-cursor0`), and saving passwords needs a keyring such as GNOME Keyring.

### Update

Quit Spotator and run the command in step 2 again. Your settings and passwords stay. (`uv tool upgrade` won't do: it can say "Nothing to upgrade" when there is something newer.)

### Uninstall

```sh
uv tool uninstall spotator
```

That leaves your settings and passwords. To remove those too on a Mac, delete the folders `~/.config/spotator` and `~/Library/Caches/spotator`, and the `spotator` items in Keychain Access. [Privacy](#privacy) says where they are on other systems.

## Set up

**In AetherSDR**
1. Turn TCI on: *Settings → Autostart TCI with AetherSDR*, or the **TCI** tile in the applet drawer (the ▼ at the right end of the applet buttons).
2. Get spots: *Settings → SpotHub…*, **Cluster** tab, enter your callsign and **Connect**.
3. Click a spot's label on the panadapter. (A double-click in SpotHub's Spot List only tunes, and *SpotHub → Display → Passive* blocks clicks from reaching TCI.)

**In Spotator**, open **Settings…** (⌘, on a Mac):

| Tab | What to set |
|---|---|
| Home and map | Your grid square (`FN31pr`) or coordinates (`41.71, -72.73`); miles or km; street map at local zoom; the five zoom radii. |
| Display | Map theme (Dark, Light, Night red, or match the system); greyline on or off and how strong; how long old spots take to fade. |
| Rotator | The model, its address and GS-232A port; your antenna, for the beam-width wedge; for the ARCO, its VNC port and password. |
| Turning | The Turn hotkey: ⌃⌥T on a Mac, Ctrl+Alt+T elsewhere, or none. The turn offset (0 to start; [Turn offset](#turn-offset)). |
| Spots and callbooks | AetherSDR's TCI address: `ws://localhost:50001`, or with AetherSDR on another computer, that computer's address in place of `localhost`. Your QRZ and HamQTH log-ins, and how long their answers are kept. |

**On a microHAM ARCO**, open the LAN menu, tick **CONTROL PROTOCOL** and set it to **Yaesu GS-232A**. Changing any LAN setting switches the ARCO's LAN off: tick **LAN ENABLED** again before leaving the menu. The ARCO takes four connections at once, so other rotator software can stay connected too.

## Turning

Every way of turning goes to the heading in the **Turn to** box:

- **Turn**, or Return in the box.
- **The Turn hotkey.** On a Mac it works from any app, AetherSDR included, using the system's hotkey registration (no Accessibility permission needed). On Windows and Linux it works while Spotator's window is in front, for now.
- **Turn automatically on spot clicks** (off by default): spots clicked in AetherSDR, and spots and cluster and RBN marks clicked on the map. Only the latest click turns, along the short path. Typed lookups always wait for Turn, and a spot with no trustworthy heading never turns. With **Sweep each clicked spot** on in the Beam Sweep window, a click sweeps around its reported heading instead ([Beam sweep](#beam-sweep)).
- **Double-click a row** in *Last 30 spots* to turn back to it.

If nothing can be turned (empty box, rotator not connected), Spotator says why, and beeps too when the turn came from the hotkey, auto-turn or the history, since you may be looking elsewhere. **Stop** (or Esc) stops the rotator whoever started the turn.

> Spotator moves real hardware. Auto-turn is off until you tick it, and the history is there to turn back after a mis-click.

## Beam sweep

**Rotator → Beam Sweep…**, or **Beam sweep…** in the Rotator card, turns the antenna across a range while reading a signal, then plots signal against heading and finds the best heading.

A spot's reported heading is the great-circle bearing from your home to where the callbook puts the station. Your own installation (the antenna, the tower, what's around them) can make the best heading in practice differ from it by a few degrees or more. The sweep is for finding out.

<img src="docs/beam-sweep.png" width="480" alt="The Beam Sweep window after a sweep around a spot's reported heading: the gain at the best heading, and a turn offset offered">

- **Around the reported heading** (the one in the Turn box, from the spot you clicked) is the usual sweep. It starts with a plain turn to the reported heading, waits for the rotator to come to rest, and reads the signal there for 2 seconds. Then it sweeps ±N° around it: out to one edge, across to the other, and back. If the antenna already points there, it skips the turn and just takes the reading.
- **Or around the antenna's heading,** wherever it points now, or a **full circle**. A sector is ±10° to ±170° (±45° to start with). Before you start, the window says roughly how long it will take: on the ARCO, about a minute for ±45° around a spot, up to half a minute more when the turn there has to go the long way round, and about two minutes for a circle.
- **Deep sweep** (off by default) is for a signal that comes and goes: CW, or a contest station listening between calls, where a single pass can cross the best heading during a gap and miss it. After the reading at the reported heading (4 seconds instead of 2), it sweeps a narrow window around it first, then wider ones out to the full sector, each both ways: ±15°, ±30° then ±45° for ±45°. The headings near the middle, where the best one most likely is, are crossed six times, the edges twice. Each heading's level is taken while the signal was there: readings more than 6 dB below that heading's strongest are left out, so the gaps don't drag it down. It takes about twice as long (about 2 minutes for ±45° around a spot). It applies to sector sweeps and to each clicked spot's sweep; a full circle is swept the ordinary way.
- **Sweep each clicked spot** (off by default) does the sweep around the reported heading by itself for every spot you click, in AetherSDR or on the map, in place of *Turn automatically*. A newer click takes over from a sweep that's running, and a spot with no heading never moves the rotator. The Beam Sweep window opens to show it, without taking the focus from AetherSDR.
- **The signal** is a slice's S-meter, which AetherSDR's TCI sends every 200 ms. Spotator picks the slice focused in AetherSDR; pick another in the list if you like.
- **Both ways, averaged.** The rotator sweeps across and back without stopping between turns. Each S-meter reading gets the heading at the moment it arrived, worked out from the heading polls either side of it (every 0.25 s during a sweep). A reading always trails the antenna a little, and the two directions trail it in opposite ways, so the average cancels it out. A fade (QSB) during only one of the passes counts half, too.
- **The best heading** is the middle of the beam's −3 dB points. Spotator also gives the −3 dB beamwidth and, after a full circle, how far down the far side is. If the beam doesn't fall 3 dB on both sides within the sector, it says the peak may be outside it.
- **The result, big, at the end:** how much stronger the best heading is than where the sweep started, such as **+3.4 dB at 258°**, with one line under it: "vs -74 dBm at 275° (reported, W6CALL) · beamwidth 30°". The start is the reported heading, or the antenna's for a sweep around it. If the difference is within the scatter of the readings, the line says so, and the starting heading is as good; if the start was best, the headline says that. Hover it for the result in full. The main window's note says it in a line too, for a click's sweep that left the focus in AetherSDR.
- **The plot comes first.** The window keeps its text short, so the plot gets the room: hover **Deep sweep**, **Sweep each clicked spot**, **Start Sweep**, the result and the turn offset line for the full text. The status line under the result shows only what the result should be read with (a peak that may be outside the sector, a long way round at an end stop).
- **Against the reported heading:** for example, "Best 258°, 17° anticlockwise of the reported 275° (W6CALL), 3 dB stronger than at 275°". The level at the reported heading comes from the reading taken there before the sweep, averaged with the sweep's own readings there.
- **Afterwards the rotator stays where the sweep ended.** **Turn to Best** turns to the best heading when you press it.
- **A steady carrier** gives the clearest result, such as a beacon or a broadcast station. For a station that comes and goes, tick **Deep sweep**. Either way, leave the slice alone while the sweep runs. A strong signal off the back shows up as a second lobe.

Safety:

- A sweep starts only when you press **Start Sweep**, or, with **Sweep each clicked spot** on, when a spot you click resolves to a heading.
- **Stop** or **Esc**, in either window, stops the rotator. So do closing the sweep window, quitting, and disconnecting or changing the rotator's address in Settings mid-sweep.
- Spotator also stops the rotator if it turns the wrong way where no end stop is in the way (the front panel or another program), if it hasn't moved 6 s after a turn, or if the S-meter readings stop for 5 s. If the connection is lost, no Stop can be sent, and Spotator says so.
- While a sweep runs, spot clicks (in AetherSDR or on the map) don't turn the rotator, unless **Sweep each clicked spot** is on: then the latest click's sweep takes over. **Turn** and the hotkey still turn it, and end the sweep.

How it moves: the controller picks the way round, so every turn Spotator sends is less than 180° ahead in the direction it wants, and the next one goes out before the rotator reaches the last, so it doesn't slow down.

The end stops of the tested ARCO's 450° rotator are near south, where headings from 135° to 225° can be reached from either side. GS-232A only ever reports the heading, so Spotator follows every heading it reads to work out which side the rotator is on. Once it knows, it plans each sweep on the rotator's own range, so no turn runs into a stop.

- When it can't know (the rotator has stayed between 135° and 225° since Spotator connected), the first move goes somewhere only one side reaches, by whichever way the controller picks. That settles it.
- If the controller still goes the long way round at a stop, the sweep follows. It leaves out the readings from that turn, lets the rotator arrive, and carries on from there, repeating the pass it interrupted. The result says it happened. If the rotator goes the long way round a second time for the same pass, its stops aren't where Spotator expects, and the sweep stops.
- A sector across the stops that's wider than the overlap can't be swept from either side alone. It's swept in two parts, one from each side, with a turn round between them.
- A full circle runs from south to south through north, from whichever end is nearer.

### Turn offset

If the beam is always best some way off the heading the rotator says (the antenna clamped to the mast a little off, the controller calibrated a little out), the sweeps show it. Each finished sweep around a spot's reported heading, with its best heading inside the sector, is kept (the last 30): the call, the reported heading, the best one, and the turn offset in use. Below the result, a line says where the best heading typically was against the reported one, and how many sweeps agree.

Once at least 5 sweeps, from directions at least 60° apart, mostly agree (two in three within 10° of the typical one), it suggests a **turn offset** in Spotator, such as −17°, with **Use −17°** to take it. One direction alone, or sweeps that disagree, point to the paths or the beam's width rather than the rotator, so then it suggests nothing. Under 5° isn't worth one. **Forget sweeps** starts the count again.

With a turn offset, Spotator adds it to every turn it sends and takes it off every heading it reads, so every heading in Spotator is where the beam points: a turn to 275° with −17° sends the rotator to 258°. Set it by hand, change it or take it off (0) in Settings → Turning; the sign is what's added to get the rotator's heading. Changing it ends a running sweep. Spotator never changes the controller's settings. If your controller has a heading offset of its own, you could set it there instead and leave Spotator's at 0.

When one is in use, Spotator says so:

- The main window shows it under the big heading, with the rotator's own: "Turn offset −17°: the rotator itself reads 258°." A turn's note says where the rotator was sent.
- The Beam Sweep window's plot says **Turn offset −17°** in its corner. A sweep's result says where the rotator itself was at the best heading, and the main window's note after a sweep says its headings include the offset.
- The controller's own display, the ARCO's screen, and other programs connected to it still show the rotator's own heading.

**Sweeps check it.** With an offset in use, only the sweeps made with it count, so they check it rather than repeat what set it: "Turn offset −17° in use: holds over 5 sweeps." (hover it for the detail). If 5 or more of them agree the beam is now 5° or more off (the antenna slipped, say), it suggests the new total, taking the one in use into account: best 8° clockwise with −17° in use suggests **−9°**, in place of −17°, not 8° more. Changing the offset starts the count again.

## Where the heading comes from

Spotator uses a location only when it is the station's own, precise one:

- **QRZ:** a location set by the station, a geocoded address, the station's grid, or a ZIP code centre. A state or country centre is shown as a warning with the heading it would give, never used.
- **HamQTH:** the station's locator (4 characters or more); its latitude and longitude only when they fall inside that locator.
- **Portable and prefixed calls** (`W1CALL/P`, `VP2V/W1CALL`): a home record returned instead is not used; the station may be elsewhere.

Each spot shows its source, e.g. *Location: QRZ, location set by the station*.

## The spot and the history

Each spot shows the call and frequency (or "(typed)" for a call you looked up), then the name and location from the first callbook record returned, even when that record gives no heading. If it is another call's record, such as W1CALL's for VP2V/W1CALL, Spotator says whose.

**Last 30 spots** is a table that scrolls, newest first: time, call, heading (or "⚠ none"), the heading you turned to (✓), MHz, name and location. Click a row to show that spot again; double-click it to turn to it.

## Menus

- **File:** Look Up a Call… (⌘L; Ctrl+L on Windows and Linux), ARCO Screen…, Spot Sources…, Settings…, Quit. On a Mac, Settings, Quit and About sit in the Spotator menu as usual.
- **Rotator:** Connect/Disconnect, Turn to the Heading in the Box, Stop (Esc), Beam Sweep…, Turn Automatically on Spot Clicks.
- **Map:** the five zoom levels (⌘1–⌘5; Ctrl+1–5 on Windows and Linux), Zoom In, Zoom Out, Map Clicks Tune AetherSDR, Only the Active Band's Spots, Show Greyline and Theme.
- **Window** (Mac) and **Help**.

## The map

Azimuthal equidistant, centred on home. Five zoom levels (Local, State, Country, Country+, World) plus any radius between; at World the ring is the far side of the Earth. It opens at Country+.

- Local zoom can show OpenStreetMap street tiles (needs internet). They are cached and fetched at most two at a time, with an identifying User-Agent, following OSM's tile usage policy.
- Beyond that, offline Natural Earth outlines: coasts, lakes, borders, states and provinces, cities.
- Orange is the rotator's heading, with a soft wedge as wide as your antenna's beam (typical widths for Yagis of 2 to 6+ elements, Hexbeam and Moxon, or your own). Dashed cyan is the heading in the Turn box, yellow the selected spot.
- Other spots fade to faint ghosts as they age; the newest and the selected one stay solid. Spots beyond the radius sit on the ring in their direction. Clicking the map sets a heading.
- The greyline: the night side shaded, easing through twilight from sunset to 12° below the horizon, with a small sun where it is overhead. Its strength is up to you.
- Three themes: Dark, Light, and Night, a dim red for dark-adapted eyes.
- Spot colours of your own, in Settings → Display: AetherSDR spots, the selected spot, cluster spots and RBN spots. **Default** goes back to the theme's colour (AetherSDR's, for cluster and RBN). A colour you choose is kept in every theme, Night included.

## Cluster and RBN spots on the map

AetherSDR tells TCI programs only about the spot you click, so for the rest of the band Spotator connects to the spot sources itself. **Spot sources…** (also in the File menu) has the same Cluster and RBN tabs as AetherSDR's SpotHub, with the same defaults:

- **Server:** a drop-down of public servers, AetherSDR's own default first and selected. The cluster list has 18 more, 14 of them marked *carries RBN*: clusters that pass Reverse Beacon Network spots on, from the DXLab wiki's list and RBN's own. The RBN list has RBN's two ports, then those 14. Servers you've used are listed below. Or type your own, as `host` or `host:port`. Public servers come and go, so if one doesn't answer, try another.
- **Cluster:** Server, Port (7300), Callsign, Auto-Connect, Startup Commands (sent after every login), Hide Unverified (GoCluster nodes only), Connect/Disconnect (it says so if the callsign or server is missing), a console with Send, and the spot colour (also in Settings → Display). Spotator reads the spots of DX Spider, AR-Cluster, CC Cluster and GoCluster nodes. Clusters that carry RBN send its spots only when asked: `SET/SKIMMER` on CC Cluster (add `SET/FT8` and `SET/FT4` for digital) and on DX Spider (`SET/SKIMMER FT8 FT4` for digital); W3LPL's welcome says `set/skimmer`. Put it under Startup Commands.
- **RBN:** the same, plus a rate limit. The default is `telnet.reversebeacon.net` port 7000 (CW and RTTY); port 7001 carries FT8. The Reverse Beacon Network asks people to connect through a DX cluster that carries its spots rather than to its own servers, which are meant for cluster nodes; either works here. Spots from skimmers (spotters ending `-#`) count as RBN on the map whichever tab they come through, so one cluster connection can carry both; the RBN tab keeps only those.
- **SSID:** if AetherSDR is logged in to the same node with your call, some cluster software drops one of the two sessions. Give Spotator an SSID (it logs in as `CALL-2`, say), or use a different node. Spotator won't log its own two tabs in to one server with the same call.
- **Copy from AetherSDR** fills in both tabs from AetherSDR's own SpotHub settings. It only reads them, from a copy, and connects nothing.
- **Map:** which sources and bands to show, how long spots stay (30 minutes by default), and whether to look them up.

Nothing connects until you enter a callsign and press **Connect**, or turn on Auto-Connect.

**Spots: Cluster, RBN** at the bottom right of the main window shows at a glance whether each kind of spot is coming in, so coming back to Spotator you can see whether you need to connect:

- **Green, live:** one of its spots came in within the last 5 minutes, on a connection that's still up. A skimmer's spot counts as RBN whichever tab it came in on, so RBN can be live through a cluster that carries it.
- **Amber:** its tab is connecting, retrying after a drop, or connected with no spots yet or none lately. A cluster sends RBN spots only when asked (`SET/SKIMMER`), so an RBN tab on a cluster stays amber without it.
- **Red, off:** nothing that could bring them is connected. The tooltip says whether Auto-Connect is on.

Each says its state in words too, and its tooltip has the details. Click one to open Spot sources at its tab.

Each call goes on the map once, at the best position known for it:

1. **Filled mark:** where a callbook places the station, or a grid square the spot carries (GoCluster's grid column, the DX side of a propagation report such as `EN61<ES>FN31`, or a lone grid in the comment).
2. **Hollow, dashed mark:** the centre of the call's country, from its prefix ([cty.dat](https://www.country-files.com/)). For a big country that can be a long way off.

While spots are on the map, Spotator looks them up in your callbook for a better position, gently, so QRZ and HamQTH aren't pestered:

- **Saved answers first.** Every lookup's answer is kept on this computer, 30 days unless you set otherwise in **Settings → Spots and callbooks → Keep answers for** (1 to 365 days), so during a contest weekend each call goes to QRZ or HamQTH once. A call with no precise position is asked again after a week at most, in case its record gains one. Saved answers go on the map at once and cost nobody anything. A spot you click uses them too.
- **Then slowly:** one call at a time, at least 20 seconds apart, only calls inside the map's current radius, country-only ones and the newest first.
- **Within a budget:** map spots wait once 100 lookups have gone out in the last hour, or 500 in the last day. That counts every lookup, the ones you click included, and survives a restart. A spot you click is always looked up.

**Spot sources → Map** shows how many lookups went out in the last hour and day, and how many answers are saved. **Settings → Spots and callbooks → Clear Saved Lookups** forgets them all. A busy RBN feed sends far more calls than this pace allows; most stay where their prefix puts them until they're saved.

**Click a mark** to treat it like a spot clicked in AetherSDR: with **Map clicks tune AetherSDR** ticked (under the TCI status at the bottom right, and in the Map menu; off by default), Spotator tunes AetherSDR's focused slice to the spot's frequency (its mode stays as it is). It looks the call up in QRZ or HamQTH, shows it under Spot with its heading, and adds it to the history. Press **Turn**, or with *Turn automatically on spot clicks* on, it turns by itself. Clicking a spot that's already been looked up works the same way, from its saved answer. The heading always comes from the lookup, never from where the mark sits: a mark placed by its country, or a call the callbook can't place precisely, gives no heading and never turns. Point at a mark or spot and it gets a ring, a hand pointer and a label with its call, so you know a click will take it; a click flashes the mark at once, before the lookup comes back. Rest the pointer there to see who spotted it, when, and how its position was found. A click anywhere else on the map just puts that bearing in the Turn box.

### Only the active band's spots

Tick **Only the active band's spots** (under **Map clicks tune AetherSDR** at the bottom right, or in the Map menu; off by default) to keep the map to the band AetherSDR's focused slice is tuned to. It follows you when you change band or slice:

- A call shows only if it was spotted on that band, with its spot there, even if it was spotted somewhere else since. Spots you clicked earlier on other bands leave the map too, but stay in *Last 30 spots*. The selected spot always stays, since the Turn box's heading is its.
- The checkbox names the band, and so does the count at the bottom of the map. Spots on the other bands are still collected, so a new band's show at once.
- If that band is unticked in **Spot sources → Map**, a warning says so, with a link to its checkbox. Bands turned off there stay off.
- Until AetherSDR says over TCI where it's tuned, every band is shown, with a note. Before AetherSDR 26.7.4, which says which slice is focused, Spotator goes by the slice of your last spot click there, or slice A.

## microHAM ARCO screen (VNC)

**ARCO screen…** shows the ARCO's own display, view-only. The **Operate** switch, off each time the window opens, passes your clicks and keys to the ARCO, and those can turn the rotator. Enable VNC in the ARCO's LAN menu (default port 5900, default password `ARCO`, first 8 characters count). The ARCO allows one viewer at a time, and VNC is unencrypted: use it on your own network.

## Privacy

- **Stored on your computer:** settings in an INI file (`~/.config/spotator/spotator.ini` on macOS and Linux, `%APPDATA%\spotator\spotator.ini` on Windows), with the last 30 beam sweeps' calls and headings for the turn offset; passwords in the system keychain (macOS Keychain, Windows Credential Locker, Secret Service on Linux), never in a file; street map tiles, and callbook answers (call, name, place and position; 30 days unless set otherwise), in the system's cache folder. Clear the answers in Settings → Spots and callbooks.
- **Sent over the internet:** the callsigns you click or type, with your log-in, to QRZ.com and HamQTH (HTTPS). QRZ's login takes the password as a URL parameter, as QRZ's XML interface specifies; HamQTH's goes in the request body. The street map is on by default: whenever the map shows 120 km or less around home, it fetches tiles from OpenStreetMap's servers, which reveals roughly where home is. Turn it off in Settings → Home and map.
- **Sent to a DX cluster or RBN,** only once you press Connect or turn on Auto-Connect: your callsign to log in, your startup commands, what you type in the console, and `bye` when disconnecting. The callsigns of spots on the map, when looking them up is on, go to QRZ.com and HamQTH as above. None of this goes to AetherSDR.
- **Sent to AetherSDR,** over TCI, only when you click a spot on Spotator's map with **Map clicks tune AetherSDR** ticked (off by default): `vfo:TRX,0,FREQ_HZ;`, tuning the focused slice to that spot (the slice of your last spot click in AetherSDR before 26.7.4). Nothing else is sent.
- **Nothing else.** No telemetry, no analytics, no update checks.

## Development

```sh
git clone https://github.com/sadkins0101/Spotator.git
cd Spotator
uv venv --allow-existing && uv pip install -e '.[dev]'
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/spotator
```

(On Windows, `.venv\Scripts\` in place of `.venv/bin/`.) The tests run Qt off-screen by themselves.

The tests use no network, no real settings, cache or keychain: callbooks are faked, the rotator is a GS-232A simulator (`tests/sim.py`) on 127.0.0.1, and TCI, VNC and the DX cluster are local fake servers. The beam sweep tests use the simulator's ARCO-like motion (ramps, a 450° range and its choice of route, from measurements on a real ARCO) on a sped-up clock. On a Mac, two hotkey tests hold ⌃⌥⇧F19 for a moment. The OpenSSL check in `tests/test_vncauth.py` is skipped if OpenSSL's legacy provider is missing.

The icon, `spotator/data/icon.png`, is drawn by `tools/make_icon.py` (`--icns` also makes a macOS `.icns`). The map data is built by `tools/build_mapdata.py`; see `spotator/data/NOTICE.md`. The screenshots in `docs/` are made by `tools/make_screenshots.py`, from a staged session with test callsigns.

## Not yet checked

- **Windows and Linux.** Spotator is developed, tested and used on a Mac. Neither the app nor its test suite has been run on the others yet.
- **Every kind of cluster node.** Cluster and RBN spots have come in live, but not from every server in the list or every kind of node, and what each does when the same call logs in twice hasn't been checked. The parser follows AetherSDR's, which is in daily use.
- **QRZ records placed only at a state or country centre.** The rules follow QRZ's XML specification. The live records checked so far were all placed by the station, its address, its grid or its ZIP code, as the specification describes.

Reports welcome.

## Credits and license

Spotator is free software under the [GNU General Public License v3.0 or later](LICENSE).

- Map outlines: [Natural Earth](https://www.naturalearthdata.com/) (public domain).
- Street map: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
- Callbook data: [QRZ.com](https://www.qrz.com/). Data provided by [HamQTH.com](https://www.hamqth.com/).
- Country prefixes: `cty.dat` by Jim Reisert AD1C, [country-files.com](https://www.country-files.com/), under its MIT-style licence (see `spotator/data/NOTICE.md`).
- The DX cluster and RBN client, the spot-line parser, the cty.dat reader and the Spot Sources window are ported from [AetherSDR](https://github.com/aethersdr/AetherSDR), © the AetherSDR contributors, GPL-3.0-or-later. See [NOTICE](NOTICE).
- Built with [Qt for Python (PySide6)](https://doc.qt.io/qtforpython/), used under the LGPL v3.

Spotator is an independent project, not affiliated with AetherSDR, FlexRadio, microHAM, Yaesu, QRZ.com or HamQTH. microHAM, ARCO and Yaesu are trademarks of their owners.
