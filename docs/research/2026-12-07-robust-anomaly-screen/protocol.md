# Frozen synthetic comparison protocol

Candidate: eight matching weekdays, fixed median/MAD threshold max(10,
0.30 * median, 4 * 1.4826 * MAD), minimum median 20, abstain when scaled
MAD / median > 0.20. Existing four-week profile remains unchanged.

Use untouched seed 20261208, 300 replicates per scenario, 63 days per
replicate. Compare on identical last seven days: legacy gets immediately
preceding 28 days; candidate gets 56. Scenarios: stable null (10% jitter),
volatile null (40%), stable +/-60%, volatile -60%, stable -20%, gradual
trend null (linear +0.5% per day), and sustained -40% over holdout. Fixed
weekday means 100/110/120/115/130/80/70; independent uniform multiplicative
jitter for clicks and impressions (10x means), round counts. Single-cell
effects rotate by replicate; sustained effect on all 7 click cells.

Report TP FP TN FN and abstention separately for positive and negative
cells. Primary recall and false-alert rate use all labeled cells (abstention
is not a true negative); also report scored-only rates and coverage.
Provisional screening: stable strong effect unconditional recall >= 90%;
stable null false-alert <= 1%; volatile null false-alert <= 5%;
volatile drop60 unconditional recall >= 50%, coverage >= 70%.
All conditions required; no tuning on this diagnostic. Record negative
results; never authorize real alerts on synthetic evidence. No live data.
