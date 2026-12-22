<div align="center">

<img src="https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/svg/1f1e9-1f1ea.svg" width="18" alt="DE"> <a href="README.md">Deutsch</a> &nbsp;·&nbsp; <img src="https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/svg/1f1ec-1f1e7.svg" width="18" alt="GB"> <b>English</b>

<img src="https://cdn.jsdelivr.net/gh/Hiarni/Gimbo-Bench@main/docs/icon.png" width="96" alt="Gimbo Bench">

# Gimbo Bench · Results

**The online list of [Gimbo Bench](https://github.com/Hiarni/Gimbo-Bench): results that users chose to share.**

</div>

## How it works

- **Browse and compare** in Gimbo Bench under *Online*, no account needed: search, filter, sort by points and compare any result test by test with your own. After every test Gimbo Bench shows similar systems.
- **Share:** in Gimbo Bench under *Results*, pick your result and click *Share online*. Gimbo Bench shows what will be sent and then sends it with one click: no sign-in, no form, no name.
- **Check:** an action usually picks up new results within a minute or two, recalculates every score from the measured value and checks the test version, the kind of run and plausibility. If everything fits, the result is added to the list.
- **Remove:** in Gimbo Bench, *Remove from online list* on the result. This only works from the installation that shared it: it holds a secret key, the result only stores a hash of it. Older results that came in via an issue are removed by commenting `/remove` on the issue.

## What is stored

Hardware (processor, graphics card, memory, motherboard, drives, Windows version and performance-relevant settings), measurements, points, test version and date of the measurement, plus a hash for removing it later. No name, no account, no IP address (the inbox only counts how often an address shares per day: as a hash, deleted after two days). **Not** sent: names, PC name, serial numbers, network, drive paths and the note on the run.

## Layout

| Path | Contents |
|:--|:--|
| `index.json` | list of all results with key data and points (loaded by the app) |
| `results/<id>.json` | one result with all measurements and the system setup |
| `tools/accept.py` | check and intake (runs in the action) |
| `tools/scoring.json` | reference values per test version, as in Gimbo Bench |
| `tools/config.json` | address of the inbox, approval before adding, maximum per day and account (issues) |
| `worker/` | inbox (Cloudflare Worker): accepts shared results and holds them until the action picks them up |
