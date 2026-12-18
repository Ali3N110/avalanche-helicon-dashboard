# Avalanche Helicon Upgrade Dashboard

Public dashboard tracking how Avalanche's Helicon upgrade (Mainnet, September 22, 2026, 15:00 UTC) changed staking and the C-Chain.

**Live:** https://ali3n110.github.io/avalanche-helicon-dashboard/

## What it tracks
- ACP-236 auto-renewed staking: adoption, cycle lengths, auto-compound shares
- ACP-273 48-hour minimum terms: validators on terms under 14 days
- ACP-267 90% uptime: uptime distribution as seen by the public API node
- ACP-285 reward curve ramp (10% to 7.5% over 90 days)
- ACP-283 validator-voted gas price floor
- C-Chain transactions, active addresses, fees and fee per transaction before and after activation

## Data
- Avalanche Builder Hub stats (`build.avax.network/api/...`): daily C-Chain, staking and gas floor series
- Avalanche P-Chain and C-Chain public APIs (`api.avax.network`): live validator snapshot and gas price

`scripts/fetch_data.py` runs daily via GitHub Actions and writes `data/data.json`. It also appends one row per day to `data/validator_snapshots.csv`, so auto-renewal adoption builds its own history. If any source fails or a sanity check fails (for example, validator plus delegated stake not matching `platform.getTotalStake`), nothing is written and the previous data stays live.

No API keys and no dependencies beyond the Python standard library.

## Notes
- Before/after comparisons are not proof of cause. C-Chain transactions were already falling before Helicon.
- Daily staking rewards are recorded when staking periods end, so they are lumpy and are not a yield measure.

Built by [Ali3N](https://x.com/0x_Ali3N). Not affiliated with Ava Labs or the Avalanche Foundation. Not financial advice.
