# Forecasting experiments: what beats the shipped models

Everything here is offline analysis; nothing in the service was changed. Numbers come from
`AI/Experiments/run.py`; the commands are at the end. Neural runs that end on their wall-clock training cap
depend on the speed of the machine, so a rerun reproduces those numbers closely but not digit for digit
(see "Run notes").

## Summary

One-step-ahead test error of every candidate. Δ is the MAE difference to the boosted model with its 95 %
block-bootstrap interval; "n.s." means the interval contains 0. Neural and boosted rows are means over
3 seeds. The last row was added by a follow-up (section "Fine-tuning Chronos-2"): 3 seeds on traffic, one
seed on electricity. Full tables, per-household / per-junction errors and costs follow below.

| Candidate | Traffic MAE, junctions 1–3 | Skill | Δ vs boosted | Traffic MAE, unseen junction 4 | Electricity MAE, 28 households | Skill | Δ vs boosted | ms per prediction, 1 CPU thread (traffic / electricity) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence | 4.728 | 0 | +1.906 | 2.676 | 0.1013 | 0 | +0.0245 | 0 |
| Seasonal naive | 4.574 | +0.03 | +1.752 | 3.081 | 0.1344 | −0.33 | +0.0576 | 0 |
| Shipped weights | 5.885 | −0.25 | +3.063 | 2.187 | 0.2002 | −0.98 | +0.1234 | 0.33 / 0.31 |
| Shipped recipe, retrained | 5.980 | −0.27 | +3.158 | 2.162 | 0.2454 | −1.42 | +0.1685 | 0.31 / 0.30 |
| **XGBoost, global, rich features** | **2.822** | +0.40 | – | 2.187 | **0.0768** | +0.24 | – | 0.30 / 2.03 |
| LSTM | 2.806 | +0.41 | −0.015 n.s. | 2.117 | 0.0749 | +0.26 | −0.0019 [−0.0022, −0.0017] | 0.49 / 0.35 |
| PatchTST-style | 2.671 | +0.44 | −0.151 [−0.226, −0.082] | 2.113 | 0.0781 | +0.23 | +0.0012 [+0.0009, +0.0015] | 0.33 / 0.42 |
| DLinear | 2.921 | +0.38 | +0.100 [+0.000, +0.195] | 2.167 | 0.0883 | +0.13 | +0.0115 [+0.0112, +0.0119] | 0.05 / 0.07 |
| TiDE-style | 2.724 | +0.42 | −0.097 [−0.189, −0.004] | 2.129 | 0.0788 | +0.22 | +0.0019 [+0.0017, +0.0022] | 0.12 / 0.12 |
| EffiCANet-style | 2.708 | +0.43 | −0.114 [−0.194, −0.037] | 2.101 | 0.0807 | +0.20 | +0.0038 [+0.0036, +0.0040] | 1.46 / 1.34 |
| Chronos-Bolt base, zero-shot | 2.810 | +0.41 | −0.012 n.s. | 2.100 | 0.0776 | +0.23 | +0.0008 [+0.0004, +0.0011] | 118 / 181 |
| Chronos-2, zero-shot | 2.722 | +0.42 | −0.100 [−0.201, −0.006] | 2.102 | 0.0738 (see note) | +0.27 | −0.0030 [−0.0033, −0.0026] | 125 / 169 |
| Chronos-2, fine-tuned (LoRA) | 2.598 | +0.45 | −0.224 [−0.346, −0.121] | 2.082 | 0.0722 (see note, 1 seed) | +0.29 | −0.0046 [−0.0050, −0.0043] | 141 / 212 |

Note: the electricity data (Low Carbon London) is part of the Chronos pretraining corpus, so the Chronos
electricity numbers, zero-shot and fine-tuned, are not a test on unseen data. Where the committed weights
of the shipped models were trained is not recorded; "retrained" is the same recipe fitted on the
protocol's training split.

- Both shipped models are worse than repeating the last value. The traffic model fails on junction 1
  (MAE 11.5 against 7.0), the electricity model on 26 of 28 households.
- A global XGBoost with week lags and a trailing-level-scaled target cuts the error of the shipped models by
  52 % (traffic) and 62 % (electricity). It is the recommended replacement for both tasks.
- Neural models beat it by 2.5 % (LSTM, electricity) and by 4–5 % (PatchTST-style and EffiCANet-style,
  traffic; one test month, intervals not corrected for seven comparisons); no single neural model wins
  both tasks. Not worth a torch dependency in the service by
  itself.
- Zero-shot Chronos-2 matches the best trained models on traffic without any training, at about 400 times
  the inference cost of the boosted model.
- Fine-tuning Chronos-2 on the training split (LoRA, 2.5 to 4 minutes on the 6 GB GPU) makes it the most
  accurate candidate on traffic: 4.6 % better than zero-shot and 7.9 % better than the boosted model, both
  intervals clear of 0; no measurable change on the unseen junction 4. Its inference cost is that of the
  zero-shot model, so the recommendation (global XGBoost first) does not change; what would change it is
  listed in "Fine-tuning Chronos-2".

## Protocol

| | Electricity (LCL half-hourly, kWh per half hour) | Traffic (hourly vehicles per junction) |
| --- | --- | --- |
| Data | `datasets/sample/LCL-June2015v2_0.csv`, 30 households | `traffic.csv`, 4 junctions |
| Train | before 2013-06-01 | before 2017-01-01 |
| Validation | 2013-06-01 … 2013-09-30 | 2017-01-01 … 2017-05-31 |
| Test | 2013-10-01 … 2014-02-28 | 2017-06-01 … 2017-06-30 |
| Task | next half hour from history | next hour from history |
| Seasonal naive | same slot one day ago | same slot one week ago |

- A row is scored when its target was really recorded and the two weeks before it are available for the
  same household / junction (gaps of up to 48 steps are forward-filled in the inputs, never in the target;
  that is one day of electricity readings, and the traffic file has no gaps).
  Every candidate is scored on exactly the same rows.
- Lag, rolling and window inputs never cross a household / junction boundary and only read values strictly
  before the forecast origin. The level used for scaling is the mean of the trailing week known at the
  origin. No scaler is fitted on anything but the training split (in fact no global scaler exists: all
  scaling is per row and trailing). Unit tests perturb the target and everything after the origin, and all
  other entities, and assert that the inputs do not change (`AI/Tests/test_experiments_*.py`).
- Every choice between variants and all early stopping use the validation rows of entities that have
  training rows. The test split is scored by the `final` stage only, once per candidate, for the variant the
  `select` stage stored; `final` refuses to run twice.
- Trained models: 3 seeds (0, 1, 2). The tables give the mean test MAE over seeds and the standard deviation
  between seeds. Intervals are a block bootstrap over test days (2,000 resamples, whole days with all
  entities of that day, seed-averaged absolute errors): the 95 % interval of the MAE difference against
  persistence and against the best non-neural candidate (chosen on validation). "n.s." marks an interval
  that contains 0; only differences without that mark are claimed.
- Skill = 1 − MAE / MAE of persistence on the same rows.
- Junction 4 has no training rows (its data starts on 2017-01-01). It is never fitted or used for
  selection and is reported in its own table. Two of the 30 households stop before the validation window,
  two more stop in October 2013 (289 and 1,391 test rows); the test split has 28 households.

## Candidates

A short survey (December 2026, five web searches: GIFT-Eval / fev-bench standings, the Chronos-2 and TiRex
papers and model cards, ProbTS short-horizon tables, the 2025 "no champions in long-term forecasting"
benchmark) gave this picture: among zero-shot foundation models Chronos-2, TimesFM-2.5 and TiRex lead the
public leaderboards with margins inside their confidence intervals; among models trained per dataset,
PatchTST and iTransformer are the usual strong baselines, DLinear and the MLP family (TiDE, N-BEATS/N-HiTS)
stay competitive at a fraction of the cost, and no architecture wins consistently. One candidate per family
was therefore run.

| Candidate | Family | Status | Notes |
| --- | --- | --- | --- |
| Persistence, seasonal naive | reference | run | in every table |
| Shipped weights | boosted trees | run | `model.joblib` as committed, features built exactly like the service builders. Which rows these weights were trained on cannot be verified from the repository (they may include validation or test months); the next row is the controlled comparison |
| Shipped recipe retrained | boosted trees | run | same features and 500 trees, fitted on the protocol's training split (electricity: household MAC000002 only, as shipped) |
| XGBoost, global, rich features | boosted trees | run | one model for all entities; lags 1–24, seasonal lags (electricity 47/48/49/336, traffic 48/168), trailing means (48/336, 24/168), slot of day, day of week; no entity id. Variants: target absolute / change from last value / change divided by the trailing weekly level, squared or absolute loss |
| LSTM | recurrent | run | 1 layer, 64 units |
| PatchTST-style | patch Transformer | run | 2 layers, 64 dims, 4 heads; own re-implementation |
| DLinear | linear | run | trend / remainder split, one linear layer each |
| TiDE-style | MLP | run | 2 residual blocks of 128 units plus linear skip |
| EffiCANet-style | convolutional | run | see "EffiCANet" below |
| Chronos-Bolt small / base | pretrained, zero-shot | run | 48 M / 205 M parameters |
| Chronos-2 | pretrained, zero-shot | run | 120 M parameters, univariate use |
| Chronos-2, fine-tuned | pretrained, fine-tuned | run (follow-up) | the same model after `Chronos2Pipeline.fit` on the training split; see "Fine-tuning Chronos-2" |
| iTransformer, TSMixer | cross-variable | left out | they mix variables: electricity is served one household at a time, and a traffic model over junctions 1–3 cannot serve junction 4 |
| N-BEATS / N-HiTS | MLP | left out | at a single output step N-HiTS's multi-rate interpolation has nothing to do and N-BEATS reduces to a residual MLP, which TiDE covers |
| ModernTCN, TimesNet | convolutional | left out | the convolutional family is covered by EffiCANet |
| xLSTM | recurrent | left out | no small maintained implementation in the environment; the recurrent family is covered by the LSTM |
| TimesFM-2.5, TiRex, Moirai 2.0, TabPFN-TS | pretrained | left out | each needs its own package stack (newer torch, custom CUDA kernels for TiRex); the provided environment has torch 2.5 and only `chronos-forecasting` 2.2.2 installs on it without replacing torch. Chronos-2 is first on GIFT-Eval and fev-bench in its paper, so the family is represented by its strongest member |

All trained neural candidates are single-series ("channel-independent") models: the input is a window of
one household's / junction's own values ending at the forecast origin, divided by that series' trailing
weekly mean, optionally with the values one day and one week before the predicted step and sin/cos clock
features of the predicted step. The target is the change from the last known value in the same units. A
model therefore never knows which entity it sees and serves junction 4 and new households unchanged. For
traffic the alternative (junctions as variables of one multivariate model) was not run because it cannot
produce a forecast for junction 4.

Each trained neural candidate was compared on validation over window length (electricity 96 or 336 steps,
traffic 48 or 168) and input channels, then trained with 3 seeds. The grids are not the same size: 4 variants
for most models, 6 for the LSTM (it also tried values + clock without the seasonal channels, which is what
it chose on traffic), 4 for EffiCANet (window length x form of the block feedback). Training: AdamW, L1 loss in original
units, batch 512, early stopping on validation MAE (patience 8 evaluations), wall-clock cap of 120 s
(electricity) / 90 s (traffic) per run.

The pretrained models get the raw values of the series up to the origin (one or two weeks) and their median
forecast for the next step is used. Nothing is fitted. Model size and context length were chosen on a seeded
sample of 20,000 validation rows (traffic: all validation rows of junctions 1–3). The fine-tuned Chronos-2
of the follow-up is the exception to "nothing is fitted"; it is described in its own section.

### EffiCANet

The earlier brief named EffiCANet (Zhou et al., arXiv:2411.04669). The implementation in `efficanet.py`
follows the paper's three parts but is not the authors' code and was not validated against it:

- kept: patch embedding; the temporal large-kernel decomposed convolution (a depth-wise convolution followed
  by a depth-wise dilated convolution standing in for one large kernel); the inter-variable group convolution
  over windows of patches, on a plain and on a half-shifted grid; the global temporal-variable attention as
  squeeze-and-excitation gates over time and over variables;
- changed: the "variables" are the channels of one series (value, value one day / one week before the
  predicted step, clock) instead of different sensors; kernel sizes are scaled down to windows of 48–336
  steps (the paper's K = 55, d = 5 assume much longer inputs); 2 blocks of 32 channels; one output step.

## Results: traffic, next hour

The row "Chronos-2 (fine-tuned)" in the tables of this section was added by a follow-up and is discussed
in "Fine-tuning Chronos-2". The points below describe the original twelve candidates.

What the traffic tables say:

- **The shipped model is worse than persistence where it matters.** On junctions 1–3 the committed weights
  have MAE 5.89 against 4.73 for persistence (+1.16, interval [+0.68, +1.67]); retraining the same recipe
  on the protocol split gives the same picture (5.98). The whole loss is junction 1 (11.5 against 7.0): its
  level grew from about 20 to about 65 vehicles per hour and trees fed absolute lags cannot extrapolate. On
  junctions 2, 3 and 4 the shipped model does beat persistence, so the average hides one large failure.
- **The cleaned-up boosted model fixes that**: 2.82, skill +0.40, better than persistence on every junction
  (worst junction: 3, skill +0.24). The change-from-last-value target divided by the trailing weekly level
  is what matters (validation MAE 2.70 against 3.13–3.15 for the absolute target).
- **Three trained neural models and Chronos-2 are better than the boosted model, by 3–5 %.**
  PatchTST-style 2.67 (−0.15, [−0.23, −0.08]), EffiCANet-style 2.71 (−0.11, [−0.19, −0.04]), TiDE-style 2.72
  (−0.10, [−0.19, −0.004]) and zero-shot Chronos-2 2.72 (−0.10, [−0.20, −0.006]). The last two intervals
  only just exclude 0, and seven candidates were compared with the boosted model without any correction
  for multiple comparisons. Widening the intervals by the normal-theory Bonferroni factor for seven
  comparisons (about 1.4) leaves the PatchTST-style interval clear of 0, the EffiCANet-style one only just,
  and the other two not. Read this as: suggestive for this one month, strongest for the PatchTST-style
  model. The LSTM (2.81) and Chronos-Bolt (2.81) cannot be told apart from the boosted model; DLinear
  (2.92) is worse, but borderline (the lower end of its interval is +0.000).
- Between the learned candidates (table "Paired MAE differences", 28 uncorrected pairs): the
  PatchTST-style model is better than the LSTM (−0.14), the TiDE-style model (−0.05), DLinear and
  Chronos-Bolt with intervals excluding 0, but it cannot be told apart from the EffiCANet-style model
  (−0.04) or Chronos-2 (−0.05). EffiCANet-style, TiDE-style and Chronos-2 are not separable from each
  other. DLinear is worse than every other learned candidate. Seed-to-seed standard deviations are
  0.01–0.03.
- **Unseen junction 4**: every candidate, including the shipped one, beats persistence (2.68). The window
  models (except DLinear, 2.17) and both Chronos models reach 2.10–2.13, the boosted model 2.19; the differences to the boosted
  model (0.06–0.09) have intervals that exclude 0 for all but DLinear. No candidate fails on the junction
  it has never seen, which is the point of the trailing, per-series scaling.
- **Limits of this evidence**: the test split is one month (30 bootstrap blocks) of one year, and day blocks
  ignore the weekly dependence of traffic, so the intervals are probably somewhat too narrow; trained neural
  models mostly ran into the limit of 60 passes or the 90-second cap rather than early stopping, so they
  may still be slightly under-trained; the boosted model's hyper-parameters (depth 6, learning rate 0.05)
  were not tuned either.
- **Cost**: the boosted model answers one reading in 0.30 ms on one CPU thread and trains in 2 s. The
  PatchTST-style model needs 0.33 ms and 39 s of GPU training, the EffiCANet-style model 1.5 ms and the
  full 90 s. Chronos needs about 120 ms per prediction on a CPU thread (19 ms on the GPU) and carries
  120–205 million parameters: 400 times slower than the boosted model for the same or slightly worse error
  than the best small model.

### Tables

Rows: train 29,736, validation 14,160, test 2,880; 3 entities with training rows, unseen: ['4']. Test days (bootstrap blocks): 30. Best non-neural candidate on validation: XGBoost, global, rich features.

#### Entities with training rows (2,160 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 4.728 | - | 7.487 | +0.000 | - | +1.906 [+1.662, +2.135] | 0/3 | 0/3 | 1 (+0.00) |
| Seasonal naive | baseline | 4.574 | - | 8.303 | +0.033 | -0.154 [-0.512, +0.258] n.s. | +1.752 [+1.391, +2.145] | 2/3 | 0/3 | 3 (-0.37) |
| Shipped weights (as committed) | shipped | 5.885 | - | 9.944 | -0.245 | +1.157 [+0.682, +1.671] | +3.063 [+2.447, +3.694] | 2/3 | 0/3 | 1 (-0.65) |
| Shipped recipe, retrained on the protocol split | shipped | 5.980 | 0.189 | 10.165 | -0.265 | +1.252 [+0.745, +1.800] | +3.158 [+2.519, +3.820] | 2/3 | 0/3 | 1 (-0.68) |
| XGBoost, global, rich features | boosted | 2.822 | 0.006 | 5.400 | +0.403 | -1.906 [-2.135, -1.662] | - | 3/3 | - | 3 (+0.24) |
| LSTM | neural | 2.806 | 0.034 | 5.202 | +0.406 | -1.921 [-2.173, -1.643] | -0.015 [-0.079, +0.055] n.s. | 3/3 | 2/3 | 3 (+0.26) |
| PatchTST-style | neural | 2.671 | 0.019 | 5.090 | +0.435 | -2.057 [-2.306, -1.794] | -0.151 [-0.226, -0.082] | 3/3 | 3/3 | 3 (+0.27) |
| DLinear | neural | 2.921 | 0.017 | 5.251 | +0.382 | -1.807 [-2.046, -1.560] | +0.100 [+0.000, +0.195] | 3/3 | 1/3 | 3 (+0.22) |
| TiDE-style | neural | 2.724 | 0.012 | 5.049 | +0.424 | -2.003 [-2.280, -1.708] | -0.097 [-0.189, -0.004] | 3/3 | 3/3 | 3 (+0.26) |
| EffiCANet-style | neural | 2.708 | 0.014 | 5.074 | +0.427 | -2.020 [-2.268, -1.752] | -0.114 [-0.194, -0.037] | 3/3 | 3/3 | 3 (+0.26) |
| Chronos-Bolt (zero-shot) | pretrained | 2.810 | - | 5.152 | +0.406 | -1.918 [-2.194, -1.645] | -0.012 [-0.141, +0.108] n.s. | 3/3 | 2/3 | 3 (+0.25) |
| Chronos-2 (zero-shot) | pretrained | 2.722 | - | 5.198 | +0.424 | -2.006 [-2.252, -1.750] | -0.100 [-0.201, -0.006] | 3/3 | 3/3 | 3 (+0.25) |
| Chronos-2 (fine-tuned) | pretrained | 2.598 | 0.016 | 4.923 | +0.451 | -2.130 [-2.413, -1.841] | -0.224 [-0.346, -0.121] | 3/3 | 3/3 | 3 (+0.31) |

#### Paired MAE differences, entities with training rows

| Row minus column | xgb | lstm | patchtst | dlinear | tide | efficanet | chronos_bolt | chronos2 | chronos2_finetuned |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| XGBoost, global, rich features | - | +0.015 n.s. | +0.151 | -0.100 | +0.097 | +0.114 | +0.012 n.s. | +0.100 | +0.224 |
| LSTM | -0.015 n.s. | - | +0.136 | -0.115 | +0.082 | +0.099 | -0.003 n.s. | +0.085 n.s. | +0.209 |
| PatchTST-style | -0.151 | -0.136 | - | -0.250 | -0.053 | -0.037 n.s. | -0.139 | -0.051 n.s. | +0.073 |
| DLinear | +0.100 | +0.115 | +0.250 | - | +0.197 | +0.213 | +0.111 | +0.200 | +0.324 |
| TiDE-style | -0.097 | -0.082 | +0.053 | -0.197 | - | +0.017 n.s. | -0.085 n.s. | +0.003 n.s. | +0.127 |
| EffiCANet-style | -0.114 | -0.099 | +0.037 n.s. | -0.213 | -0.017 n.s. | - | -0.102 | -0.014 n.s. | +0.110 |
| Chronos-Bolt (zero-shot) | -0.012 n.s. | +0.003 n.s. | +0.139 | -0.111 | +0.085 n.s. | +0.102 | - | +0.088 | +0.212 |
| Chronos-2 (zero-shot) | -0.100 | -0.085 n.s. | +0.051 n.s. | -0.200 | -0.003 n.s. | +0.014 n.s. | -0.088 | - | +0.124 |
| Chronos-2 (fine-tuned) | -0.224 | -0.209 | -0.073 | -0.324 | -0.127 | -0.110 | -0.212 | -0.124 | - |

#### Unseen entities ['4'] (no training rows) (720 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 2.676 | - | 3.671 | +0.000 | - | +0.489 [+0.432, +0.546] | 0/1 | 0/1 | 4 (+0.00) |
| Seasonal naive | baseline | 3.081 | - | 4.316 | -0.151 | +0.404 [+0.176, +0.644] | +0.893 [+0.664, +1.132] | 0/1 | 0/1 | 4 (-0.15) |
| Shipped weights (as committed) | shipped | 2.187 | - | 3.097 | +0.183 | -0.489 [-0.578, -0.402] | -0.000 [-0.072, +0.076] n.s. | 1/1 | 1/1 | 4 (+0.18) |
| Shipped recipe, retrained on the protocol split | shipped | 2.162 | 0.008 | 3.067 | +0.192 | -0.514 [-0.602, -0.427] | -0.025 [-0.097, +0.048] n.s. | 1/1 | 1/1 | 4 (+0.19) |
| XGBoost, global, rich features | boosted | 2.187 | 0.014 | 3.122 | +0.183 | -0.489 [-0.546, -0.432] | - | 1/1 | - | 4 (+0.18) |
| LSTM | neural | 2.117 | 0.008 | 3.005 | +0.209 | -0.559 [-0.639, -0.483] | -0.070 [-0.106, -0.034] | 1/1 | 1/1 | 4 (+0.21) |
| PatchTST-style | neural | 2.113 | 0.011 | 3.024 | +0.210 | -0.563 [-0.642, -0.484] | -0.074 [-0.114, -0.033] | 1/1 | 1/1 | 4 (+0.21) |
| DLinear | neural | 2.167 | 0.003 | 3.054 | +0.190 | -0.510 [-0.584, -0.435] | -0.020 [-0.067, +0.024] n.s. | 1/1 | 1/1 | 4 (+0.19) |
| TiDE-style | neural | 2.129 | 0.008 | 3.026 | +0.204 | -0.547 [-0.628, -0.467] | -0.058 [-0.101, -0.016] | 1/1 | 1/1 | 4 (+0.20) |
| EffiCANet-style | neural | 2.101 | 0.006 | 2.991 | +0.215 | -0.576 [-0.660, -0.491] | -0.087 [-0.129, -0.045] | 1/1 | 1/1 | 4 (+0.22) |
| Chronos-Bolt (zero-shot) | pretrained | 2.100 | - | 3.003 | +0.215 | -0.576 [-0.661, -0.491] | -0.087 [-0.146, -0.033] | 1/1 | 1/1 | 4 (+0.22) |
| Chronos-2 (zero-shot) | pretrained | 2.102 | - | 3.037 | +0.215 | -0.574 [-0.669, -0.478] | -0.085 [-0.158, -0.019] | 1/1 | 1/1 | 4 (+0.21) |
| Chronos-2 (fine-tuned) | pretrained | 2.082 | 0.005 | 2.979 | +0.222 | -0.595 [-0.684, -0.497] | -0.105 [-0.166, -0.041] | 1/1 | 1/1 | 4 (+0.22) |

#### Paired MAE differences, unseen entities ['4'] (no training rows)

| Row minus column | xgb | lstm | patchtst | dlinear | tide | efficanet | chronos_bolt | chronos2 | chronos2_finetuned |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| XGBoost, global, rich features | - | +0.070 | +0.074 | +0.020 n.s. | +0.058 | +0.087 | +0.087 | +0.085 | +0.105 |
| LSTM | -0.070 | - | +0.003 n.s. | -0.050 | -0.012 n.s. | +0.016 n.s. | +0.017 n.s. | +0.015 n.s. | +0.035 n.s. |
| PatchTST-style | -0.074 | -0.003 n.s. | - | -0.053 | -0.016 n.s. | +0.013 n.s. | +0.013 n.s. | +0.011 n.s. | +0.032 n.s. |
| DLinear | -0.020 n.s. | +0.050 | +0.053 | - | +0.038 n.s. | +0.066 | +0.067 | +0.065 | +0.085 |
| TiDE-style | -0.058 | +0.012 n.s. | +0.016 n.s. | -0.038 n.s. | - | +0.029 | +0.029 n.s. | +0.027 n.s. | +0.048 n.s. |
| EffiCANet-style | -0.087 | -0.016 n.s. | -0.013 n.s. | -0.066 | -0.029 | - | +0.001 n.s. | -0.002 n.s. | +0.019 n.s. |
| Chronos-Bolt (zero-shot) | -0.087 | -0.017 n.s. | -0.013 n.s. | -0.067 | -0.029 n.s. | -0.001 n.s. | - | -0.002 n.s. | +0.018 n.s. |
| Chronos-2 (zero-shot) | -0.085 | -0.015 n.s. | -0.011 n.s. | -0.065 | -0.027 n.s. | +0.002 n.s. | +0.002 n.s. | - | +0.021 n.s. |
| Chronos-2 (fine-tuned) | -0.105 | -0.035 n.s. | -0.032 n.s. | -0.085 | -0.048 n.s. | -0.019 n.s. | -0.018 n.s. | -0.021 n.s. | - |

#### Test MAE per entity (mean over seeds)

| Entity | Persistence (last value) | Seasonal naive | Shipped weights (as committed) | Shipped recipe, retrained on the protocol split | XGBoost, global, rich features | LSTM | PatchTST-style | DLinear | TiDE-style | EffiCANet-style | Chronos-Bolt (zero-shot) | Chronos-2 (zero-shot) | Chronos-2 (fine-tuned) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 6.976 | 5.485 | 11.506 | 11.746 | 3.154 | 3.109 | 2.919 | 3.408 | 3.035 | 3.010 | 3.300 | 3.096 | 2.996 |
| 2 | 3.282 | 2.842 | 2.942 | 2.958 | 2.318 | 2.408 | 2.221 | 2.314 | 2.248 | 2.214 | 2.201 | 2.117 | 2.085 |
| 3 | 3.925 | 5.396 | 3.208 | 3.236 | 2.993 | 2.903 | 2.873 | 3.042 | 2.890 | 2.900 | 2.928 | 2.952 | 2.712 |
| 4 | 2.676 | 3.081 | 2.187 | 2.162 | 2.187 | 2.117 | 2.113 | 2.167 | 2.129 | 2.101 | 2.100 | 2.102 | 2.082 |

#### Chronos-2 (fine-tuned) against Chronos-2 (zero-shot), per entity

| Entity | Test rows | MAE Chronos-2 (fine-tuned) | MAE Chronos-2 (zero-shot) | dMAE vs Chronos-2 (zero-shot) [95 %] | MAE XGBoost, global, rich features | dMAE vs XGBoost, global, rich features [95 %] |
| --- | --- | --- | --- | --- | --- | --- |
| all with training rows | 2,160 | 2.598 | 2.722 | -0.124 [-0.212, -0.052] | 2.822 | -0.224 [-0.346, -0.121] |
| all unseen | 720 | 2.082 | 2.102 | -0.021 [-0.062, +0.026] n.s. | 2.187 | -0.105 [-0.166, -0.041] |
| 1 | 720 | 2.996 | 3.096 | -0.100 [-0.209, +0.008] n.s. | 3.154 | -0.159 [-0.328, -0.011] |
| 2 | 720 | 2.085 | 2.117 | -0.032 [-0.067, +0.001] n.s. | 2.318 | -0.233 [-0.343, -0.122] |
| 3 | 720 | 2.712 | 2.952 | -0.240 [-0.502, -0.046] | 2.993 | -0.281 [-0.525, -0.111] |
| 4 | 720 | 2.082 | 2.102 | -0.021 [-0.062, +0.026] n.s. | 2.187 | -0.105 [-0.166, -0.041] |

#### Size, training time and inference time

| Candidate | Chosen variant | Val MAE (seeds) | Size | Parameters | Train s (mean) | Peak GPU MiB while training | ms per single prediction (1 CPU thread) | ms per single prediction (GPU) | us per prediction, batched | Training stopped by |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | default | 4.121 | no parameters | 0 | 0.0 | - | 0.00 | - | - | - |
| Seasonal naive | default | 5.351 | no parameters | 0 | 0.0 | - | 0.00 | - | - | - |
| Shipped weights (as committed) | default | 4.540 | 500 trees, depth 6, 11 features | 54,810 | 0.0 | - | 0.33 | - | - | - |
| Shipped recipe, retrained on the protocol split | default | 4.373 / 4.501 / 4.484 | 500 trees, depth 6, 11 features | 54,388 | 0.4 | - | 0.31 | - | - | early stopping or tree limit |
| XGBoost, global, rich features | scaled_change/absolute | 2.703 / 2.697 / 2.704 | 501 trees, depth 6, 30 features | 60,081 | 1.8 | - | 0.30 | - | - | early stopping or tree limit |
| LSTM | week/value+clock | 2.705 / 2.686 / 2.739 | 22,401 parameters, 168-step window | 22,401 | 26.3 | - | 0.49 | - | 3.7 | round limit |
| PatchTST-style | week/value+clock+seasonal | 2.646 / 2.674 / 2.651 | 76,865 parameters, 168-step window | 76,865 | 38.8 | - | 0.33 | - | 5.2 | early stopping, round limit |
| DLinear | week/value+clock+seasonal | 2.854 / 2.867 / 2.856 | 2,354 parameters, 168-step window | 2,354 | 3.7 | - | 0.05 | - | 0.4 | early stopping |
| TiDE-style | short/value+clock+seasonal | 2.679 / 2.693 / 2.678 | 153,298 parameters, 48-step window | 153,298 | 8.4 | - | 0.12 | - | 0.2 | early stopping, round limit |
| EffiCANet-style | week/multiplicative | 2.635 / 2.668 / 2.653 | 64,873 parameters, 168-step window | 64,873 | 91.4 | - | 1.46 | - | 29.6 | time budget |
| Chronos-Bolt (zero-shot) | bolt-base/2w | 2.752 | 205,292,928 parameters (pretrained), 336-step context | 205,292,928 | 0.0 | - | 118.28 | 19.15 | 1460.2 | - |
| Chronos-2 (zero-shot) | chronos-2/2w | 2.688 | 119,477,664 parameters (pretrained), 336-step context | 119,477,664 | 0.0 | - | 125.17 | 18.80 | 1910.6 | - |
| Chronos-2 (fine-tuned) | lora/lr1e-4 | 2.585 / 2.597 / 2.593 | 119,477,664 parameters (1,206,912 LoRA weights trained), 336-step context | 119,477,664 | 146.6 | 2165 | 141.16 | 18.66 | 1807.3 | - |

#### Variants compared on the validation split (seed 0)

| Candidate | Variant | Val MAE | Train s | Chosen |
| --- | --- | --- | --- | --- |
| XGBoost, global, rich features | absolute/squared | 3.135 | 1 |  |
| XGBoost, global, rich features | absolute/absolute | 3.153 | 2 |  |
| XGBoost, global, rich features | change/squared | 2.938 | 1 |  |
| XGBoost, global, rich features | change/absolute | 2.918 | 2 |  |
| XGBoost, global, rich features | scaled_change/squared | 2.764 | 1 |  |
| XGBoost, global, rich features | scaled_change/absolute | 2.703 | 2 | yes |
| LSTM | short/value | 2.850 | 7 |  |
| LSTM | short/value+clock | 2.716 | 9 |  |
| LSTM | short/value+clock+seasonal | 2.723 | 9 |  |
| LSTM | week/value | 2.846 | 24 |  |
| LSTM | week/value+clock | 2.705 | 26 | yes |
| LSTM | week/value+clock+seasonal | 2.742 | 26 |  |
| PatchTST-style | short/value | 2.824 | 27 |  |
| PatchTST-style | short/value+clock+seasonal | 2.672 | 27 |  |
| PatchTST-style | week/value | 2.724 | 27 |  |
| PatchTST-style | week/value+clock+seasonal | 2.646 | 37 | yes |
| DLinear | short/value | 3.213 | 4 |  |
| DLinear | short/value+clock+seasonal | 2.937 | 4 |  |
| DLinear | week/value | 2.969 | 2 |  |
| DLinear | week/value+clock+seasonal | 2.854 | 4 | yes |
| TiDE-style | short/value | 2.862 | 10 |  |
| TiDE-style | short/value+clock+seasonal | 2.679 | 9 | yes |
| TiDE-style | week/value | 2.740 | 9 |  |
| TiDE-style | week/value+clock+seasonal | 2.864 | 10 |  |
| EffiCANet-style | short/multiplicative | 2.641 | 84 |  |
| EffiCANet-style | short/residual | 2.702 | 90 |  |
| EffiCANet-style | week/multiplicative | 2.635 | 90 | yes |
| EffiCANet-style | week/residual | 2.787 | 92 |  |
| Chronos-Bolt (zero-shot) | bolt-small/1w | 2.898 | 0 |  |
| Chronos-Bolt (zero-shot) | bolt-small/2w | 2.779 | 0 |  |
| Chronos-Bolt (zero-shot) | bolt-base/1w | 2.903 | 0 |  |
| Chronos-Bolt (zero-shot) | bolt-base/2w | 2.752 | 0 | yes |
| Chronos-2 (zero-shot) | chronos-2/1w | 2.861 | 0 |  |
| Chronos-2 (zero-shot) | chronos-2/2w | 2.688 | 0 | yes |
| Chronos-2 (fine-tuned) | lora/lr1e-5 | 2.652 | 153 |  |
| Chronos-2 (fine-tuned) | lora/lr1e-4 | 2.585 | 147 | yes |
| Chronos-2 (fine-tuned) | full/lr1e-6 | 2.621 | 110 |  |

## Results: electricity, next half hour

The row "Chronos-2 (fine-tuned)" in the tables of this section was added by a follow-up and is discussed
in "Fine-tuning Chronos-2". The points below describe the original twelve candidates.

What the electricity tables say:

- **The shipped model has twice the error of persistence**: 0.200 against 0.101 kWh, and it is better than
  persistence for 2 of 28 households (one of them MAC000002, the only household it was trained on: 0.102
  against 0.110). For the worst household (MAC000012) its error is 7 times that of persistence. Retraining the same recipe on the
  protocol split changes nothing (0.245). A model fitted on one household's absolute lags does not transfer.
- **One global boosted model with rich features: 0.0768, skill +0.24**, better than persistence for 27 of 28
  households. The exception is MAC000018 (0.0328 against 0.0295, skill −0.11), a household with long flat
  stretches where "no change" is hard to beat; no trained candidate beats persistence there. The absolute
  loss matters (validation 0.0580 against 0.0638 for squared loss); the target encoding does not.
- **The LSTM is 2.5 % better than the boosted model**: 0.0749, difference −0.0019 with interval
  [−0.0022, −0.0017]. The seed-to-seed standard deviation is 0.0002 for the LSTM and 0.0001 for the boosted
  model, a tenth of the difference. Per household the LSTM is better than the boosted model for 19 of 28 and
  worse for 9 (from the per-household table: between 36 % better and 21 % worse), and it ties persistence
  on MAC000018 instead of losing to it.
- **The other trained neural models lose to the boosted model**: PatchTST-style +0.0012, TiDE-style +0.0019,
  EffiCANet-style +0.0038, DLinear +0.0115 (all intervals exclude 0; DLinear beats persistence for only
  22 of 28 households). The PatchTST-style and EffiCANet-style models were cut off by the 120-second
  training cap after about 5 and 2.6 passes over the training rows, so their numbers are "what two minutes
  of a 6 GB GPU buy", not their ceiling. The LSTM used 56–59 of its 60 allowed evaluation rounds; the
  boosted model stopped at its limit of 3,000 trees. Neither side was tuned beyond the variants listed.
- **Chronos-2 has the lowest error, 0.0738** (−0.0030 against the boosted model, [−0.0033, −0.0026];
  −0.0010 against the LSTM, interval excluding 0, see the paired table) and is the only candidate that is not worse than
  persistence for any household. **This is not a clean zero-shot result**: the Chronos-2 paper lists
  "London Smart Meters" (the Low Carbon London data these files come from) among its pretraining datasets,
  and the corpus of the original Chronos paper, which Chronos-Bolt was trained on, has it among its
  training ("in-domain") datasets, so the pretrained models may have seen these very households including
  the test months. The number is an upper bound on what a pretrained model does on
  unseen households, not evidence that it beats a model trained on our data. Chronos-2 is also clearly
  worse than the boosted model on single households (MAC000004: 0.026 against 0.016). Chronos-Bolt base
  (0.0776) is slightly worse than the boosted model (+0.0008, [+0.0004, +0.0011]).
- **Cost**: boosted model 2.0 ms per prediction on one CPU thread (3,000 trees), 23 s of training; LSTM
  0.35 ms, 23 thousand parameters, 2 minutes of GPU training; Chronos-2 169 ms on a CPU thread (17 ms on
  the GPU) and 119 million parameters.

### Tables

Rows: train 626,321, validation 163,944, test 188,865; 30 entities with training rows, unseen: none. Test days (bootstrap blocks): 151. Best non-neural candidate on validation: XGBoost, global, rich features.

#### Entities with training rows (188,865 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 0.1013 | - | 0.2522 | +0.000 | - | +0.0245 [+0.0237, +0.0253] | 0/28 | 1/28 | MAC000002 (+0.00) |
| Seasonal naive | baseline | 0.1344 | - | 0.2796 | -0.327 | +0.0331 [+0.0309, +0.0355] | +0.0576 [+0.0558, +0.0596] | 8/28 | 0/28 | MAC000018 (-1.65) |
| Shipped weights (as committed) | shipped | 0.2002 | - | 0.3435 | -0.977 | +0.0990 [+0.0978, +0.1003] | +0.1234 [+0.1218, +0.1252] | 2/28 | 0/28 | MAC000012 (-6.31) |
| Shipped recipe, retrained on the protocol split | shipped | 0.2454 | 0.0089 | 0.3823 | -1.422 | +0.1441 [+0.1430, +0.1453] | +0.1685 [+0.1670, +0.1702] | 1/28 | 0/28 | MAC000012 (-12.29) |
| XGBoost, global, rich features | boosted | 0.0768 | 0.0001 | 0.1740 | +0.242 | -0.0245 [-0.0253, -0.0237] | - | 27/28 | - | MAC000018 (-0.11) |
| LSTM | neural | 0.0749 | 0.0002 | 0.1707 | +0.261 | -0.0264 [-0.0273, -0.0256] | -0.0019 [-0.0022, -0.0017] | 27/28 | 19/28 | MAC000018 (-0.00) |
| PatchTST-style | neural | 0.0781 | 0.0006 | 0.1733 | +0.229 | -0.0232 [-0.0241, -0.0224] | +0.0012 [+0.0009, +0.0015] | 27/28 | 8/28 | MAC000018 (-0.05) |
| DLinear | neural | 0.0883 | 0.0004 | 0.1831 | +0.128 | -0.0130 [-0.0137, -0.0123] | +0.0115 [+0.0112, +0.0119] | 22/28 | 1/28 | MAC000018 (-0.27) |
| TiDE-style | neural | 0.0788 | 0.0000 | 0.1746 | +0.222 | -0.0225 [-0.0234, -0.0216] | +0.0019 [+0.0017, +0.0022] | 27/28 | 7/28 | MAC000018 (-0.04) |
| EffiCANet-style | neural | 0.0807 | 0.0002 | 0.1745 | +0.204 | -0.0206 [-0.0214, -0.0198] | +0.0038 [+0.0036, +0.0040] | 26/28 | 3/28 | MAC000018 (-0.13) |
| Chronos-Bolt (zero-shot) | pretrained | 0.0776 | - | 0.1714 | +0.234 | -0.0237 [-0.0246, -0.0228] | +0.0008 [+0.0004, +0.0011] | 27/28 | 20/28 | MAC000018 (-0.01) |
| Chronos-2 (zero-shot) | pretrained | 0.0738 | - | 0.1690 | +0.271 | -0.0274 [-0.0284, -0.0264] | -0.0030 [-0.0033, -0.0026] | 28/28 | 23/28 | MAC000018 (+0.01) |
| Chronos-2 (fine-tuned) | pretrained | 0.0722 | - | 0.1668 | +0.287 | -0.0291 [-0.0300, -0.0281] | -0.0046 [-0.0050, -0.0043] | 28/28 | 25/28 | MAC000018 (+0.02) |

#### Paired MAE differences, entities with training rows

| Row minus column | xgb | lstm | patchtst | dlinear | tide | efficanet | chronos_bolt | chronos2 | chronos2_finetuned |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| XGBoost, global, rich features | - | +0.0019 | -0.0012 | -0.0115 | -0.0019 | -0.0038 | -0.0008 | +0.0030 | +0.0046 |
| LSTM | -0.0019 | - | -0.0032 | -0.0135 | -0.0039 | -0.0058 | -0.0027 | +0.0010 | +0.0027 |
| PatchTST-style | +0.0012 | +0.0032 | - | -0.0103 | -0.0007 | -0.0026 | +0.0005 | +0.0042 | +0.0059 |
| DLinear | +0.0115 | +0.0135 | +0.0103 | - | +0.0096 | +0.0077 | +0.0108 | +0.0145 | +0.0162 |
| TiDE-style | +0.0019 | +0.0039 | +0.0007 | -0.0096 | - | -0.0019 | +0.0012 | +0.0049 | +0.0066 |
| EffiCANet-style | +0.0038 | +0.0058 | +0.0026 | -0.0077 | +0.0019 | - | +0.0031 | +0.0068 | +0.0085 |
| Chronos-Bolt (zero-shot) | +0.0008 | +0.0027 | -0.0005 | -0.0108 | -0.0012 | -0.0031 | - | +0.0037 | +0.0054 |
| Chronos-2 (zero-shot) | -0.0030 | -0.0010 | -0.0042 | -0.0145 | -0.0049 | -0.0068 | -0.0037 | - | +0.0017 |
| Chronos-2 (fine-tuned) | -0.0046 | -0.0027 | -0.0059 | -0.0162 | -0.0066 | -0.0085 | -0.0054 | -0.0017 | - |

#### Test MAE per entity (mean over seeds)

| Entity | Persistence (last value) | Seasonal naive | Shipped weights (as committed) | Shipped recipe, retrained on the protocol split | XGBoost, global, rich features | LSTM | PatchTST-style | DLinear | TiDE-style | EffiCANet-style | Chronos-Bolt (zero-shot) | Chronos-2 (zero-shot) | Chronos-2 (fine-tuned) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| MAC000002 | 0.1099 | 0.1619 | 0.1022 | 0.1025 | 0.0937 | 0.0935 | 0.0941 | 0.1001 | 0.0954 | 0.0965 | 0.0930 | 0.0917 | 0.0883 |
| MAC000003 | 0.1697 | 0.1559 | 0.3136 | 0.3303 | 0.1003 | 0.0867 | 0.1032 | 0.1271 | 0.0952 | 0.1020 | 0.1081 | 0.0909 | 0.0847 |
| MAC000004 | 0.0692 | 0.0592 | 0.3191 | 0.4544 | 0.0163 | 0.0146 | 0.0209 | 0.0632 | 0.0354 | 0.0441 | 0.0386 | 0.0261 | 0.0201 |
| MAC000006 | 0.0373 | 0.0358 | 0.1715 | 0.2815 | 0.0234 | 0.0243 | 0.0254 | 0.0297 | 0.0283 | 0.0294 | 0.0251 | 0.0230 | 0.0223 |
| MAC000007 | 0.1125 | 0.1555 | 0.1969 | 0.2381 | 0.0936 | 0.0918 | 0.0937 | 0.0989 | 0.0940 | 0.0958 | 0.0903 | 0.0883 | 0.0859 |
| MAC000008 | 0.1253 | 0.1853 | 0.1387 | 0.1431 | 0.1042 | 0.1037 | 0.1053 | 0.1124 | 0.1065 | 0.1032 | 0.1030 | 0.1032 | 0.1025 |
| MAC000009 | 0.1001 | 0.0972 | 0.1520 | 0.1727 | 0.0728 | 0.0682 | 0.0720 | 0.0781 | 0.0749 | 0.0779 | 0.0677 | 0.0624 | 0.0606 |
| MAC000010 | 0.2140 | 0.2980 | 0.2124 | 0.2165 | 0.1843 | 0.1827 | 0.1856 | 0.1921 | 0.1848 | 0.1856 | 0.1823 | 0.1817 | 0.1811 |
| MAC000011 | 0.0956 | 0.1526 | 0.1141 | 0.1170 | 0.0833 | 0.0825 | 0.0842 | 0.0874 | 0.0840 | 0.0842 | 0.0813 | 0.0809 | 0.0799 |
| MAC000012 | 0.0285 | 0.0465 | 0.2084 | 0.3786 | 0.0180 | 0.0217 | 0.0202 | 0.0296 | 0.0275 | 0.0302 | 0.0258 | 0.0178 | 0.0162 |
| MAC000013 | 0.0305 | 0.0393 | 0.1194 | 0.1880 | 0.0270 | 0.0253 | 0.0246 | 0.0268 | 0.0267 | 0.0268 | 0.0246 | 0.0214 | 0.0207 |
| MAC000018 | 0.0295 | 0.0782 | 0.0512 | 0.0539 | 0.0328 | 0.0296 | 0.0312 | 0.0376 | 0.0307 | 0.0334 | 0.0298 | 0.0294 | 0.0289 |
| MAC000019 | 0.0633 | 0.0681 | 0.1245 | 0.1727 | 0.0477 | 0.0484 | 0.0471 | 0.0509 | 0.0475 | 0.0494 | 0.0457 | 0.0410 | 0.0402 |
| MAC000020 | 0.0713 | 0.0992 | 0.1756 | 0.2297 | 0.0574 | 0.0576 | 0.0592 | 0.0632 | 0.0597 | 0.0595 | 0.0574 | 0.0578 | 0.0571 |
| MAC000021 | 0.0797 | 0.1520 | 0.0962 | 0.0975 | 0.0747 | 0.0732 | 0.0752 | 0.0840 | 0.0756 | 0.0755 | 0.0724 | 0.0709 | 0.0698 |
| MAC000022 | 0.0490 | 0.0696 | 0.0843 | 0.0978 | 0.0449 | 0.0423 | 0.0424 | 0.0500 | 0.0426 | 0.0450 | 0.0393 | 0.0380 | 0.0376 |
| MAC000023 | 0.1223 | 0.2097 | 0.1791 | 0.1979 | 0.1115 | 0.1085 | 0.1125 | 0.1166 | 0.1127 | 0.1116 | 0.1089 | 0.1077 | 0.1069 |
| MAC000024 | 0.2722 | 0.4129 | 0.3757 | 0.3993 | 0.2250 | 0.2221 | 0.2286 | 0.2478 | 0.2335 | 0.2330 | 0.2241 | 0.2158 | 0.2140 |
| MAC000025 | 0.1059 | 0.1057 | 0.3534 | 0.4907 | 0.0693 | 0.0711 | 0.0768 | 0.0935 | 0.0752 | 0.0807 | 0.0758 | 0.0736 | 0.0699 |
| MAC000026 | 0.0956 | 0.1498 | 0.1088 | 0.1093 | 0.0819 | 0.0786 | 0.0808 | 0.0879 | 0.0834 | 0.0837 | 0.0777 | 0.0751 | 0.0737 |
| MAC000027 | 0.0650 | 0.0865 | 0.1134 | 0.1299 | 0.0518 | 0.0520 | 0.0527 | 0.0567 | 0.0536 | 0.0529 | 0.0505 | 0.0502 | 0.0500 |
| MAC000028 | 0.0903 | 0.0696 | 0.3697 | 0.5122 | 0.0594 | 0.0383 | 0.0564 | 0.0805 | 0.0517 | 0.0611 | 0.0506 | 0.0510 | 0.0455 |
| MAC000029 | 0.0382 | 0.0553 | 0.2409 | 0.4005 | 0.0296 | 0.0327 | 0.0332 | 0.0397 | 0.0340 | 0.0339 | 0.0339 | 0.0313 | 0.0305 |
| MAC000030 | 0.1212 | 0.1967 | 0.1633 | 0.1708 | 0.1082 | 0.1058 | 0.1093 | 0.1140 | 0.1100 | 0.1105 | 0.1067 | 0.1050 | 0.1032 |
| MAC000032 | 0.1734 | 0.1461 | 0.4472 | 0.5037 | 0.0933 | 0.0951 | 0.1036 | 0.1224 | 0.0984 | 0.1041 | 0.0988 | 0.0947 | 0.0912 |
| MAC000033 | 0.0550 | 0.0807 | 0.1347 | 0.1693 | 0.0471 | 0.0474 | 0.0479 | 0.0491 | 0.0487 | 0.0480 | 0.0468 | 0.0466 | 0.0456 |
| MAC000034 | 0.2073 | 0.1323 | 0.5232 | 0.5513 | 0.0984 | 0.0824 | 0.0922 | 0.1286 | 0.0847 | 0.0908 | 0.1020 | 0.0880 | 0.0881 |
| MAC000035 | 0.1132 | 0.2433 | 0.1307 | 0.1348 | 0.1064 | 0.1044 | 0.1082 | 0.1172 | 0.1072 | 0.1088 | 0.1063 | 0.1060 | 0.1051 |

#### Chronos-2 (fine-tuned) against Chronos-2 (zero-shot), per entity

| Entity | Test rows | MAE Chronos-2 (fine-tuned) | MAE Chronos-2 (zero-shot) | dMAE vs Chronos-2 (zero-shot) [95 %] | MAE XGBoost, global, rich features | dMAE vs XGBoost, global, rich features [95 %] |
| --- | --- | --- | --- | --- | --- | --- |
| all with training rows | 188,865 | 0.0722 | 0.0738 | -0.0017 [-0.0018, -0.0016] | 0.0768 | -0.0046 [-0.0050, -0.0043] |
| MAC000002 | 7,200 | 0.0883 | 0.0917 | -0.0034 [-0.0041, -0.0027] | 0.0937 | -0.0054 [-0.0072, -0.0036] |
| MAC000003 | 7,201 | 0.0847 | 0.0909 | -0.0063 [-0.0074, -0.0052] | 0.1003 | -0.0157 [-0.0192, -0.0124] |
| MAC000004 | 7,201 | 0.0201 | 0.0261 | -0.0060 [-0.0066, -0.0053] | 0.0163 | +0.0039 [+0.0031, +0.0047] |
| MAC000006 | 7,201 | 0.0223 | 0.0230 | -0.0007 [-0.0008, -0.0006] | 0.0234 | -0.0011 [-0.0015, -0.0008] |
| MAC000007 | 7,197 | 0.0859 | 0.0883 | -0.0024 [-0.0030, -0.0018] | 0.0936 | -0.0077 [-0.0098, -0.0058] |
| MAC000008 | 1,391 | 0.1025 | 0.1032 | -0.0008 [-0.0015, -0.0000] | 0.1042 | -0.0017 [-0.0041, +0.0008] n.s. |
| MAC000009 | 7,201 | 0.0606 | 0.0624 | -0.0017 [-0.0022, -0.0014] | 0.0728 | -0.0122 [-0.0138, -0.0106] |
| MAC000010 | 7,201 | 0.1811 | 0.1817 | -0.0006 [-0.0012, -0.0000] | 0.1843 | -0.0032 [-0.0049, -0.0015] |
| MAC000011 | 7,200 | 0.0799 | 0.0809 | -0.0009 [-0.0012, -0.0006] | 0.0833 | -0.0034 [-0.0043, -0.0025] |
| MAC000012 | 7,200 | 0.0162 | 0.0178 | -0.0016 [-0.0020, -0.0013] | 0.0180 | -0.0018 [-0.0025, -0.0011] |
| MAC000013 | 7,201 | 0.0207 | 0.0214 | -0.0007 [-0.0008, -0.0005] | 0.0270 | -0.0063 [-0.0068, -0.0058] |
| MAC000018 | 7,201 | 0.0289 | 0.0294 | -0.0005 [-0.0007, -0.0003] | 0.0328 | -0.0039 [-0.0048, -0.0030] |
| MAC000019 | 7,201 | 0.0402 | 0.0410 | -0.0008 [-0.0011, -0.0005] | 0.0477 | -0.0075 [-0.0085, -0.0064] |
| MAC000020 | 7,201 | 0.0571 | 0.0578 | -0.0007 [-0.0010, -0.0004] | 0.0574 | -0.0003 [-0.0009, +0.0003] n.s. |
| MAC000021 | 7,200 | 0.0698 | 0.0709 | -0.0010 [-0.0015, -0.0006] | 0.0747 | -0.0048 [-0.0060, -0.0038] |
| MAC000022 | 7,195 | 0.0376 | 0.0380 | -0.0004 [-0.0006, -0.0002] | 0.0449 | -0.0073 [-0.0081, -0.0065] |
| MAC000023 | 7,201 | 0.1069 | 0.1077 | -0.0007 [-0.0012, -0.0003] | 0.1115 | -0.0046 [-0.0060, -0.0034] |
| MAC000024 | 7,201 | 0.2140 | 0.2158 | -0.0018 [-0.0029, -0.0007] | 0.2250 | -0.0110 [-0.0143, -0.0079] |
| MAC000025 | 7,201 | 0.0699 | 0.0736 | -0.0037 [-0.0045, -0.0029] | 0.0693 | +0.0007 [-0.0007, +0.0021] n.s. |
| MAC000026 | 7,201 | 0.0737 | 0.0751 | -0.0013 [-0.0018, -0.0009] | 0.0819 | -0.0081 [-0.0093, -0.0070] |
| MAC000027 | 7,192 | 0.0500 | 0.0502 | -0.0002 [-0.0004, -0.0000] | 0.0518 | -0.0018 [-0.0023, -0.0012] |
| MAC000028 | 289 | 0.0455 | 0.0510 | -0.0055 [-0.0100, -0.0003] | 0.0594 | -0.0139 [-0.0203, -0.0074] |
| MAC000029 | 7,189 | 0.0305 | 0.0313 | -0.0008 [-0.0009, -0.0006] | 0.0296 | +0.0010 [+0.0003, +0.0016] |
| MAC000030 | 7,200 | 0.1032 | 0.1050 | -0.0018 [-0.0023, -0.0013] | 0.1082 | -0.0050 [-0.0064, -0.0038] |
| MAC000032 | 7,201 | 0.0912 | 0.0947 | -0.0035 [-0.0047, -0.0023] | 0.0933 | -0.0021 [-0.0048, +0.0009] n.s. |
| MAC000033 | 7,200 | 0.0456 | 0.0466 | -0.0010 [-0.0013, -0.0008] | 0.0471 | -0.0015 [-0.0019, -0.0010] |
| MAC000034 | 7,197 | 0.0881 | 0.0880 | +0.0000 [-0.0012, +0.0011] n.s. | 0.0984 | -0.0103 [-0.0140, -0.0071] |
| MAC000035 | 7,201 | 0.1051 | 0.1060 | -0.0009 [-0.0013, -0.0005] | 0.1064 | -0.0013 [-0.0025, -0.0000] |

#### Size, training time and inference time

| Candidate | Chosen variant | Val MAE (seeds) | Size | Parameters | Train s (mean) | Peak GPU MiB while training | ms per single prediction (1 CPU thread) | ms per single prediction (GPU) | us per prediction, batched | Training stopped by |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | default | 0.0766 | no parameters | 0 | 0.0 | - | 0.00 | - | - | - |
| Seasonal naive | default | 0.0960 | no parameters | 0 | 0.0 | - | 0.00 | - | - | - |
| Shipped weights (as committed) | default | 0.1702 | 500 trees, depth 6, 24 features | 53,724 | 0.0 | - | 0.31 | - | - | - |
| Shipped recipe, retrained on the protocol split | default | 0.2412 / 0.2134 / 0.2273 | 500 trees, depth 6, 24 features | 52,972 | 1.0 | - | 0.30 | - | - | early stopping or tree limit |
| XGBoost, global, rich features | absolute/absolute | 0.0580 / 0.0582 / 0.0579 | 3000 trees, depth 6, 32 features | 363,034 | 22.9 | - | 2.03 | - | - | early stopping or tree limit |
| LSTM | short/value+clock+seasonal | 0.0571 / 0.0564 / 0.0570 | 22,913 parameters, 96-step window | 22,913 | 121.1 | - | 0.35 | - | 2.5 | time budget |
| PatchTST-style | week/value | 0.0589 / 0.0589 / 0.0582 | 73,409 parameters, 336-step window | 73,409 | 125.2 | - | 0.42 | - | 9.3 | time budget |
| DLinear | week/value+clock+seasonal | 0.0670 / 0.0673 / 0.0670 | 4,706 parameters, 336-step window | 4,706 | 29.7 | - | 0.07 | - | 0.8 | early stopping |
| TiDE-style | short/value | 0.0604 / 0.0605 / 0.0606 | 91,618 parameters, 96-step window | 91,618 | 56.2 | - | 0.12 | - | 0.1 | round limit |
| EffiCANet-style | short/multiplicative | 0.0614 / 0.0616 / 0.0619 | 46,265 parameters, 96-step window | 46,265 | 131.6 | - | 1.34 | - | 16.6 | time budget |
| Chronos-Bolt (zero-shot) | bolt-base/2w | 0.0569 | 205,292,928 parameters (pretrained), 672-step context | 205,292,928 | 0.0 | - | 181.39 | 19.44 | 2693.0 | - |
| Chronos-2 (zero-shot) | chronos-2/2w | 0.0541 | 119,477,664 parameters (pretrained), 672-step context | 119,477,664 | 0.0 | - | 169.03 | 17.16 | 3721.0 | - |
| Chronos-2 (fine-tuned) | lora/lr1e-4 | 0.0529 | 119,477,664 parameters (1,206,912 LoRA weights trained), 672-step context | 119,477,664 | 253.2 | 3013 | 211.53 | 18.95 | 3559.1 | - |

#### Variants compared on the validation split (seed 0)

| Candidate | Variant | Val MAE | Train s | Chosen |
| --- | --- | --- | --- | --- |
| XGBoost, global, rich features | absolute/squared | 0.0638 | 9 |  |
| XGBoost, global, rich features | absolute/absolute | 0.0580 | 25 | yes |
| XGBoost, global, rich features | change/squared | 0.0638 | 8 |  |
| XGBoost, global, rich features | change/absolute | 0.0580 | 24 |  |
| XGBoost, global, rich features | scaled_change/squared | 0.0645 | 13 |  |
| XGBoost, global, rich features | scaled_change/absolute | 0.0599 | 26 |  |
| LSTM | short/value | 0.0606 | 121 |  |
| LSTM | short/value+clock | 0.0596 | 122 |  |
| LSTM | short/value+clock+seasonal | 0.0571 | 122 | yes |
| LSTM | week/value | 0.0639 | 120 |  |
| LSTM | week/value+clock | 0.0626 | 125 |  |
| LSTM | week/value+clock+seasonal | 0.0593 | 122 |  |
| PatchTST-style | short/value | 0.0591 | 123 |  |
| PatchTST-style | short/value+clock+seasonal | 0.0599 | 126 |  |
| PatchTST-style | week/value | 0.0589 | 125 | yes |
| PatchTST-style | week/value+clock+seasonal | 0.0604 | 125 |  |
| DLinear | short/value | 0.0688 | 5 |  |
| DLinear | short/value+clock+seasonal | 0.0679 | 24 |  |
| DLinear | week/value | 0.0676 | 8 |  |
| DLinear | week/value+clock+seasonal | 0.0670 | 45 | yes |
| TiDE-style | short/value | 0.0604 | 56 | yes |
| TiDE-style | short/value+clock+seasonal | 0.0606 | 58 |  |
| TiDE-style | week/value | 0.0604 | 58 |  |
| TiDE-style | week/value+clock+seasonal | 0.0623 | 68 |  |
| EffiCANet-style | short/multiplicative | 0.0614 | 136 | yes |
| EffiCANet-style | short/residual | 0.0626 | 132 |  |
| EffiCANet-style | week/multiplicative | 0.0623 | 126 |  |
| EffiCANet-style | week/residual | 0.0645 | 126 |  |
| Chronos-Bolt (zero-shot) | bolt-small/1w | 0.0587 | 0 |  |
| Chronos-Bolt (zero-shot) | bolt-small/2w | 0.0582 | 0 |  |
| Chronos-Bolt (zero-shot) | bolt-base/1w | 0.0573 | 0 |  |
| Chronos-Bolt (zero-shot) | bolt-base/2w | 0.0569 | 0 | yes |
| Chronos-2 (zero-shot) | chronos-2/1w | 0.0550 | 0 |  |
| Chronos-2 (zero-shot) | chronos-2/2w | 0.0541 | 0 | yes |
| Chronos-2 (fine-tuned) | lora/lr1e-5 | 0.0536 | 250 |  |
| Chronos-2 (fine-tuned) | lora/lr1e-4 | 0.0529 | 253 | yes |
| Chronos-2 (fine-tuned) | full/lr1e-6 | 0.0531 | 162 |  |

## Does the electricity ranking hold on all six sample files?

The best non-neural candidate and the best trained neural candidate on the validation split of the first
file (the boosted model and the LSTM) were retrained on all six sample files; Chronos-2, which had the
lowest validation error, would need about an hour for 1.03 million test rows and was not repeated. Both were
run with the variants chosen on the first file, three seeds each, and scored on the same test window.

- The ranking holds: LSTM 0.0796, boosted model 0.0807, persistence 0.0970. The LSTM's advantage shrinks to
  1.4 % (−0.0011, [−0.0012, −0.0010]); it had the same 120 seconds for six times the data.
- Skill against persistence is lower than on the first file (+0.17 and +0.18 instead of +0.24 and +0.26):
  the first 30 households are easier than the average household.
- Per household: the boosted model is worse than persistence for 5 of 147 households, the LSTM for 3. All
  five are small in absolute terms: MAC000197 is an almost always empty meter (99.8 % zeros in the test
  window; persistence MAE below 0.0001, models 0.0002, which is where the table's "skill −5" comes from),
  MAC000148 (0.0011 against 0.0015–0.0017), MAC000018 (0.0295 against 0.0333 and 0.0298), and for the
  boosted model also MAC000131 and MAC000164 (1 % and 5 % worse). The LSTM beats the boosted model for 90 of 147 households.
- The per-household table (147 rows) is in `runs/six-files/electricity/h1/report.md` after rerunning.

### Tables (164 households with training rows, 147 in the test split)

Rows: train 3,961,234, validation 881,123, test 1,031,007; 164 entities with training rows, unseen: none. Test days (bootstrap blocks): 151. Best non-neural candidate on validation: XGBoost, global, rich features.

#### Entities with training rows (1,031,007 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 0.0970 | - | 0.2231 | +0.000 | - | +0.0163 [+0.0159, +0.0166] | 0/147 | 5/147 | MAC000002 (+0.00) |
| Seasonal naive | baseline | 0.1396 | - | 0.2874 | -0.439 | +0.0426 [+0.0407, +0.0445] | +0.0589 [+0.0571, +0.0606] | 12/147 | 1/147 | MAC000197 (-2.59) |
| XGBoost, global, rich features | boosted | 0.0807 | 0.0001 | 0.1848 | +0.168 | -0.0163 [-0.0166, -0.0159] | - | 142/147 | - | MAC000197 (-5.10) |
| LSTM | neural | 0.0796 | 0.0001 | 0.1822 | +0.179 | -0.0174 [-0.0177, -0.0170] | -0.0011 [-0.0012, -0.0010] | 144/147 | 90/147 | MAC000197 (-4.85) |

#### Size, training time and inference time

| Candidate | Chosen variant | Val MAE (seeds) | Size | Parameters | Train s (mean) | Peak GPU MiB while training | ms per single prediction (1 CPU thread) | ms per single prediction (GPU) | us per prediction, batched | Training stopped by |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | default | 0.0770 | no parameters | 0 | 0.0 | - | 0.00 | - | - | - |
| Seasonal naive | default | 0.1052 | no parameters | 0 | 0.0 | - | 0.00 | - | - | - |
| XGBoost, global, rich features | absolute/absolute | 0.0625 / 0.0625 / 0.0626 | 3000 trees, depth 6, 32 features | 364,526 | 97.8 | - | 1.25 | - | - | early stopping or tree limit |
| LSTM | short/value+clock+seasonal | 0.0623 / 0.0624 / 0.0624 | 22,913 parameters, 96-step window | 22,913 | 122.3 | - | 0.35 | - | 2.2 | time budget |

## A first look at 24 hours ahead (direct forecast)

The same harness with `--horizon 24` (traffic) and `--horizon 48` (electricity): the model predicts the value
24 hours after the forecast origin directly, from the same kind of inputs (everything strictly before the
origin). Variants were chosen again on validation at this horizon. Only the boosted model, one trained
neural model per task (the best one-step model on validation among those cheap to train) and, for traffic,
Chronos-2 were run. Persistence is now the value 24 hours before the target, which for electricity is the
same forecast as the daily seasonal naive.

- *Traffic*: the weekly seasonal naive (4.57) is a strong reference a day ahead, and the boosted model
  (4.27) cannot be told apart from it on junctions 1–3 (difference 0.31, [−0.19, +0.80]). The
  PatchTST-style model (3.77) and zero-shot Chronos-2 (3.74) are about 12 % better than the boosted model
  (−0.50, [−0.86, −0.20] and −0.53, [−0.83, −0.27]). On junction 4 all three are close (2.43, 2.36, 2.36;
  differences to the boosted model not separable from 0).
- *Electricity*: boosted model 0.1060, LSTM 0.1051 (−0.0009, [−0.0013, −0.0005], under 1 %); both beat
  persistence (0.1344) for all 28 households, by 21–22 % overall.
- The gap between the boosted model and the PatchTST-style model / Chronos-2 is larger a day ahead than
  an hour ahead on traffic in this one test month (12 % against 5 %), but the two intervals overlap and
  only one neural candidate was run, so this is not evidence of a trend. On electricity the gap stays
  under 1 %. This is a first look: one neural candidate per task, the same caps on training time, the same
  single test month for traffic.
- At this horizon the "one day before the predicted step" channel of the window models is identical to
  the value channel (the newest known value is one day old), so those models effectively have one
  seasonal channel less.

### Traffic, 24 hours ahead

Rows: train 29,736, validation 14,160, test 2,880; 3 entities with training rows, unseen: ['4']. Test days (bootstrap blocks): 30. Best non-neural candidate on validation: XGBoost, global, rich features.

#### Entities with training rows (2,160 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 8.021 | - | 13.513 | +0.000 | - | +3.753 [+2.364, +5.216] | 0/3 | 0/3 | 1 (+0.00) |
| Seasonal naive | baseline | 4.574 | - | 8.303 | +0.430 | -3.447 [-5.156, -1.838] | +0.306 [-0.189, +0.802] n.s. | 3/3 | 1/3 | 3 (+0.08) |
| XGBoost, global, rich features | boosted | 4.269 | 0.010 | 7.649 | +0.468 | -3.753 [-5.216, -2.364] | - | 3/3 | - | 3 (+0.25) |
| PatchTST-style | neural | 3.765 | 0.006 | 6.724 | +0.531 | -4.257 [-5.911, -2.716] | -0.504 [-0.861, -0.198] | 3/3 | 3/3 | 3 (+0.30) |
| Chronos-2 (zero-shot) | pretrained | 3.743 | - | 6.692 | +0.533 | -4.278 [-5.911, -2.780] | -0.526 [-0.831, -0.273] | 3/3 | 3/3 | 3 (+0.35) |

#### Unseen entities ['4'] (no training rows) (720 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 3.056 | - | 4.493 | +0.000 | - | +0.629 [+0.439, +0.814] | 0/1 | 0/1 | 4 (+0.00) |
| Seasonal naive | baseline | 3.081 | - | 4.316 | -0.008 | +0.025 [-0.289, +0.333] n.s. | +0.654 [+0.453, +0.861] | 0/1 | 0/1 | 4 (-0.01) |
| XGBoost, global, rich features | boosted | 2.427 | 0.003 | 3.544 | +0.206 | -0.629 [-0.814, -0.439] | - | 1/1 | - | 4 (+0.21) |
| PatchTST-style | neural | 2.364 | 0.007 | 3.435 | +0.226 | -0.691 [-0.911, -0.469] | -0.063 [-0.134, +0.010] n.s. | 1/1 | 1/1 | 4 (+0.23) |
| Chronos-2 (zero-shot) | pretrained | 2.355 | - | 3.443 | +0.229 | -0.701 [-0.958, -0.440] | -0.072 [-0.178, +0.032] n.s. | 1/1 | 1/1 | 4 (+0.23) |

#### Test MAE per entity (mean over seeds)

| Entity | Persistence (last value) | Seasonal naive | XGBoost, global, rich features | PatchTST-style | Chronos-2 (zero-shot) |
| --- | --- | --- | --- | --- | --- |
| 1 | 12.768 | 5.485 | 5.313 | 4.607 | 5.038 |
| 2 | 5.412 | 2.842 | 3.080 | 2.545 | 2.345 |
| 3 | 5.883 | 5.396 | 4.413 | 4.142 | 3.846 |
| 4 | 3.056 | 3.081 | 2.427 | 2.364 | 2.355 |

### Electricity, 24 hours (48 steps) ahead

Rows: train 626,321, validation 163,944, test 188,865; 30 entities with training rows, unseen: none. Test days (bootstrap blocks): 151. Best non-neural candidate on validation: XGBoost, global, rich features.

#### Entities with training rows (188,865 test rows)

| Candidate | Kind | Test MAE | Seed sd | Test RMSE | Skill | dMAE vs persistence [95 %] | dMAE vs XGBoost, global, rich features [95 %] | Entities better than persistence | Entities better than XGBoost, global, rich features | Worst entity (skill) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Persistence (last value) | baseline | 0.1344 | - | 0.2796 | +0.000 | - | +0.0285 [+0.0270, +0.0297] | 0/28 | 0/28 | MAC000002 (+0.00) |
| Seasonal naive | baseline | 0.1344 | - | 0.2796 | +0.000 | +0.0000 [+0.0000, +0.0000] n.s. | +0.0285 [+0.0270, +0.0297] | 0/28 | 0/28 | MAC000002 (+0.00) |
| XGBoost, global, rich features | boosted | 0.1060 | 0.0001 | 0.2317 | +0.212 | -0.0285 [-0.0297, -0.0270] | - | 28/28 | - | MAC000003 (+0.07) |
| LSTM | neural | 0.1051 | 0.0002 | 0.2298 | +0.218 | -0.0294 [-0.0307, -0.0279] | -0.0009 [-0.0013, -0.0005] | 28/28 | 18/28 | MAC000022 (+0.08) |

## Fine-tuning Chronos-2

A follow-up to the comparison above: Chronos-2 had only been run zero-shot, and the question was what
fine-tuning it on our data gives. It is a quick answer, not a tuning study: three configurations per task,
1,000 training steps each. The fine-tuned model is the candidate `chronos2_finetuned`; its rows are in the
result tables of both tasks, and each task has a table "Chronos-2 (fine-tuned) against Chronos-2
(zero-shot), per entity" with the intervals quoted here.

### What was done

- **Training data**: `Chronos2Pipeline.fit` gets one series per household / junction that has training rows,
  with its recorded values before the end of the training split and nothing later (traffic: 3 junctions,
  30,744 hourly values; electricity: 30 households, 646,829 half-hourly values, 0.05 % of them missing and
  left as gaps). Junction 4 is not in the training data. No validation or test value is read while fitting:
  the library's own validation option is not used.
- **Task**: the model is tuned for the task that is scored, one step ahead, from a context of two weeks
  (336 / 672 steps, the context zero-shot Chronos-2 chose on validation). Every training window has the
  full two weeks behind it, like every scored row.
- **Variants, compared on the validation sample of the zero-shot candidates (seed 0)**: LoRA adapters at the
  learning rate the library recommends (1e-5) and at ten times that rate, and all weights at the library
  default (1e-6). The grid was fixed before the selection runs (the short probe fits that came before it
  are listed in "Run notes"). LoRA uses the library's default
  adapter (rank 8 on the attention projections and the output layer, 1.2 million of 119 million weights).
- **Memory**: the library's batch size of 256 series does not fit the 6 GB card (out of memory at a 336-step
  context). LoRA ran with 64 series per update, all weights with 32 (64 runs out of memory at the 672-step
  electricity context). The full fine-tuning variant therefore saw half as many training windows.
- **Scoring**: the saved checkpoint is loaded and predicts through the same code as the zero-shot model
  (same rows, same context, median forecast, float32, adapters merged into the weights). The variant chosen
  on validation was scored on the test split once: traffic with seeds 0, 1, 2; electricity with seed 0
  only, because predicting its 188,865 test rows takes 11 minutes per seed.

| Variant | Traffic val MAE | Fit s | Peak GPU MiB | Electricity val MAE | Fit s | Peak GPU MiB |
| --- | --- | --- | --- | --- | --- | --- |
| zero-shot (no fit) | 2.688 | 0 | - | 0.0541 | 0 | - |
| LoRA, 1e-5 | 2.652 | 153 | 2177 | 0.0536 | 250 | 3025 |
| LoRA, 1e-4 (chosen for both tasks) | 2.585 | 147 | 2168 | 0.0529 | 253 | 3013 |
| all weights, 1e-6 | 2.621 | 110 | 2729 | 0.0531 | 162 | 3283 |

Every variant improves on zero-shot on validation, and the largest learning rate tried is the best one on
both tasks, so the search stopped at the edge of its grid: a higher rate or more steps may give more. That
was not tried.

### Traffic, the clean test

"Clean" as far as is known: the traffic file is not known to be part of the Chronos pretraining data, which
was not verified (see the conclusion).

- **Junctions 1–3**: test MAE 2.598 (seeds 2.576 / 2.616 / 2.600, standard deviation 0.016), against 2.722
  zero-shot and 2.822 for the boosted model. Fine-tuned minus zero-shot: −0.124, interval [−0.212, −0.052],
  4.6 %. Fine-tuned minus boosted: −0.224 [−0.346, −0.121], 7.9 %. Both intervals stay clear of 0 when they
  are widened by the factor of about 1.4 used above for the number of comparisons (the one against
  zero-shot only just: its upper end moves to about −0.02), and the difference to zero-shot is eight times
  the seed-to-seed standard deviation. It is the lowest error in the traffic table.
- **Against the best small model**: the PatchTST-style model has 2.671; fine-tuned minus PatchTST-style is
  −0.073 [−0.140, −0.013], 2.8 %. That interval only just excludes 0 and does not survive the widening:
  suggestive, not shown.
- **Per junction** the gain over zero-shot is clear only for junction 3 (−0.240 [−0.502, −0.046]); for
  junction 1 (−0.100 [−0.209, +0.008]) and junction 2 (−0.032 [−0.067, +0.001]) the intervals contain 0.
  Against the boosted model it is better on each of the three junctions with intervals excluding 0.
- **Unseen junction 4**: 2.082 against 2.102 zero-shot, −0.021 [−0.062, +0.026]: no measurable change.
  Fine-tuning on junctions 1–3 neither helped nor hurt the junction it never saw; it stays better than
  persistence (2.676) and than the boosted model (2.187, −0.105 [−0.166, −0.041]) there, as zero-shot was.
- The limits of the traffic evidence stated above apply unchanged: one test month, 30 day blocks, three
  junctions with training data.

### Electricity, not a test on unseen data

Low Carbon London is in the Chronos pretraining corpus (see the electricity results above), so the model
may have seen these households, test months included, before any fine-tuning. Neither Chronos electricity
number says what the model does on households it has not seen. With that limit, and on one seed:

- Test MAE 0.0722 against 0.0738 zero-shot (−0.0017 [−0.0018, −0.0016], 2.3 %), 0.0749 for the LSTM
  (−0.0027 [−0.0030, −0.0024]) and 0.0768 for the boosted model (−0.0046 [−0.0050, −0.0043], 6.0 %).
- Per household it is better than zero-shot for 27 of 28 (MAC000034 is a tie) and better than the boosted
  model for 25 of 28; it is worse than the boosted model on MAC000004 (0.0201 against 0.0163, interval
  excluding 0) and MAC000029 (0.0305 against 0.0296), and not separable on MAC000025.
- **MAC000018**, the household no trained model beats persistence on: 0.0289 against 0.0295 for
  persistence, difference −0.0006 [−0.0015, +0.0003]. A tie, like zero-shot (0.0294) and the LSTM (0.0296);
  fine-tuning does not solve that household.
- The comparison with zero-shot is fair in one respect: both models had the same pretraining, so the
  0.0017 is what the training split added. The comparison with the boosted model and the LSTM is not: they
  saw the training split only.
- Seed spread: only seed 0 was scored on the test split. On the validation sample the chosen variant gives
  0.05288, 0.05288 and 0.05289 with seeds 0, 1 and 2 (two extra fits, validation rows only): a spread of
  0.00001 against a gain of 0.0012 over zero-shot. The single test seed is therefore unlikely to be a lucky
  one, but the test split itself was not scored for seeds 1 and 2.

### Cost

Fine-tuning itself is cheap. Inference is exactly as expensive as zero-shot, because the adapters are
merged into the same 119 million weights.

| | Traffic | Electricity |
| --- | --- | --- |
| One LoRA fit (1,000 steps, batch 64) | 147 s, peak 2.2 GB GPU memory | 253 s, peak 3.0 GB |
| One full fit (1,000 steps, batch 32) | 110 s, peak 2.7 GB | 162 s, peak 3.3 GB |
| Selection run (3 fits + validation) | 8 minutes | 15 minutes |
| Final run | 6 minutes (2 new fits, 3 seeds scored) | 13 minutes (1 seed scored) |
| Stored per fit | 5 MB adapter (0.5 GB for a full fit) on top of the 0.5 GB base weights | same |

| Model | Parameters | ms per prediction, 1 CPU thread (traffic / electricity) | ms per prediction, GPU | ms per prediction in GPU batches of 256 |
| --- | --- | --- | --- | --- |
| XGBoost, global, rich features | 60 / 363 thousand tree nodes | 0.30 / 2.03 | - | - |
| PatchTST-style / LSTM (best small model per task) | 77 / 23 thousand | 0.33 / 0.35 | - | 0.005 / 0.003 |
| Chronos-Bolt small, zero-shot (validation only) | 48 million | 31 / 42 | 9.6 / 9.6 | 0.32 / 0.61 |
| Chronos-Bolt base, zero-shot | 205 million | 118 / 181 | 19.2 / 19.4 | 1.46 / 2.69 |
| Chronos-2, zero-shot | 119 million | 125 / 169 | 18.8 / 17.2 | 1.91 / 3.72 |
| Chronos-2, fine-tuned | 119 million | 141 / 212 | 18.7 / 18.9 | 1.81 / 3.56 |

- The two Chronos-2 rows are the same network with different weights; the gap between them on the CPU is
  measurement noise (repeated measurements of this model on the shared laptop gave 115–143 ms on traffic
  and 167–212 ms on electricity).
- A fine-tuned prediction costs about 470 times (traffic) and 100 times (electricity) the boosted model on
  one CPU thread. In absolute terms one CPU thread serves 5 to 7 predictions per second, the GPU in batches
  about 300 to 550.
- **Chronos-Bolt small** is the "small and fast pretrained" option: 48 million parameters, 31–42 ms on a CPU
  thread, 4 to 5 times faster than Chronos-2. It was timed on the validation sample only and was not scored
  on the test split, because the selection had chosen the base size. Its validation MAE is 2.779 (traffic)
  and 0.0582 (electricity) against 2.688 and 0.0541 for zero-shot Chronos-2 and 2.703 and 0.0580 for the
  boosted model (electricity: the Chronos numbers are on the 20,000-row validation sample, the boosted one
  on all validation rows): faster than Chronos-2, still 20 to 100 times slower than the boosted model, and
  no more accurate than it on validation. It was not fine-tuned.

### Verdict

**Fine-tuning helps, and on the clean task the gain is real.** On traffic the fine-tuned model is 4.6 %
better than zero-shot and 7.9 % better than the recommended boosted model, with intervals and seed spread
clear of zero, for 2.5 minutes of GPU time. Before fine-tuning, Chronos-2 was "as good as the best trained
models"; after it, it has the lowest traffic error in the comparison, although its lead over the
PatchTST-style model (2.8 %) is not established. On electricity the numbers point the same way (2.3 % over
zero-shot, 6.0 % over the boosted model) but rest on one seed and on data the model was pretrained on.

**It does not change the recommendation.** The global XGBoost stays the replacement for both shipped
models, for the reasons it was chosen:

- the argument against Chronos in the service was cost, not accuracy, and fine-tuning leaves the cost where
  it was: torch and transformers in the image, 0.5 GB of weights, 140–210 ms per prediction on a CPU thread
  against 0.3–2 ms;
- the gain that is properly tested is 0.22 vehicles per hour on one test month and three junctions;
- the electricity gain over the boosted model is confounded by the pretraining data and rests on one seed;
- the boosted model already removes most of the error of the shipped models (52 % and 62 %); fine-tuned
  Chronos-2 adds 8 % and 6 % on top of that.

**It would change under these conditions**, all of them:

1. the project accepts a torch-based model in or next to the service anyway (for example a separate
   forecasting worker, or forecasts computed in batches instead of per Kafka reading). For traffic, four
   junctions with one reading per hour, 140 ms per prediction is no obstacle in itself; for electricity it
   depends on the number of households (one CPU thread covers about 8,500 predictions per half hour, a GPU
   several hundred per second);
2. the traffic gain holds on more than one test month and more than three junctions;
3. for electricity, the model is tested on households that are not in Low Carbon London (or at least in a
   repeat on all six sample files with three seeds), since the current number is not a test on unseen data;
4. the accuracy difference matters to what the service does with the forecast (congestion thresholds,
   anomaly detection); this experiment did not look at that.

If only condition 1 holds, the cheaper step is still a small trained model: the PatchTST-style model gets
two thirds of the traffic gain over the boosted model (0.151 of 0.224) at 0.33 ms per prediction and 77
thousand parameters, and the LSTM gets 40 % of the electricity gain (0.0019 of 0.0046) at 0.35 ms.

**What this follow-up did not do**

- No search beyond three configurations; the best one is at the edge of the grid, so the numbers are what
  a near-default LoRA fit gives, and more tuning may lower the error further.
- Electricity: one seed on the test split, one sample file, no test on unseen households.
- Chronos-Bolt was not fine-tuned (the installed library offers `fit` for Chronos-2 only).
- Only the one-step task; the 24-hour-ahead task was not repeated.
- The forecast quantiles of the fine-tuned model were not evaluated, only the median.

## Conclusion

**What should replace the shipped models**

- *Traffic*: the global XGBoost with week lags, the change-from-last-value target divided by the trailing
  weekly level, and no junction id. Test MAE on junctions 1–3 drops from 5.89 (shipped) and 4.73
  (persistence) to 2.82; it is better than persistence on every junction, including junction 4 which it
  never saw in training; it costs the same as the shipped model (about 500 trees, 0.3 ms per prediction,
  no new dependency).
- *Electricity*: one global XGBoost over all households with the rich lag features and the absolute loss.
  Test MAE drops from 0.200 (shipped) and 0.101 (persistence) to 0.077; better than persistence for 27 of
  28 households (142 of 147 on all six sample files).

Both are the "bar" models, not the best numbers in the tables. They are recommended because the bulk of the
gain (a 52 % and a 62 % lower error than the shipped models) comes from the features, the target and
training on all entities, and they keep the service on the library it already uses. The shipped models
should not stay: both are worse than repeating the last value.

**Are the neural models worth their cost here?**

- They do win, by a little. On electricity the LSTM is 2.5 % better than the boosted model (1.4 % on six
  files), with bootstrap intervals and seed spread well clear of zero, and it is the cheaper model at
  inference time (0.35 ms against 2.0 ms). On traffic the PatchTST-style and EffiCANet-style models are
  4–5 % better on the one test month; the LSTM is not distinguishable from the boosted model there.
- No single neural model wins both tasks: the LSTM is the best trained model on electricity and not
  separable from the boosted model on traffic; the PatchTST-style model has the lowest error on traffic
  (not separable from the EffiCANet-style model or Chronos-2) and is slightly worse than the boosted model
  on electricity (where two minutes of training were not enough for it). Averages over households hide a split picture too: the
  LSTM beats the boosted model for 19 of 28 households (90 of 147 on six files) and loses for the rest.
- The price is a torch dependency in the service image, a GPU training step and a second model format to
  maintain, for 0.002 kWh per half hour or 0.15 vehicles per hour. That is not worth it as a first step.
  If the project wants the LSTM its documentation promises, electricity is the task where it earns its
  place, as an alternative behind the same feature/scaling pipeline, not as a rescue of the shipped models.
- EffiCANet earned a place on traffic (better than the boosted model, not separable from the
  PatchTST-style model) but not on electricity, and it is the slowest small model to train and to run.

**Do pretrained models beat everything we can train?**

- On traffic zero-shot Chronos-2 is as good as the best models trained on the data (2.72 against
  2.67–2.72) and as good as anything on the junction with no training history. Zero-shot, it does not beat
  them. The
  traffic file is not known to be part of the Chronos pretraining data, but this was not verified.
- On electricity Chronos-2 has the lowest error of all, but the dataset is part of its pretraining corpus,
  so this is not evidence about unseen data.
- At 120–170 ms per prediction on a CPU thread (roughly 80 to 400 times the boosted model) and 120 million
  parameters, a foundation model does not fit a service that predicts on every Kafka reading. Its realistic
  role here is a benchmark and a cold-start fallback for entities with too little history to train on.

**Does fine-tuning Chronos-2 change that?** (follow-up, details in "Fine-tuning Chronos-2")

- Accuracy: yes on traffic. Fine-tuned on the training split with LoRA (2.5 minutes of GPU time), Chronos-2
  reaches 2.60 on junctions 1–3: 4.6 % better than zero-shot (−0.124, [−0.212, −0.052]) and 7.9 % better
  than the boosted model (−0.224, [−0.346, −0.121]), the lowest traffic error of all candidates. Its lead
  over the PatchTST-style model (2.8 %) is not established, and on the unseen junction 4 fine-tuning
  changes nothing measurable.
- On electricity it is 2.3 % better than zero-shot and 6.0 % better than the boosted model on one seed, on
  data that is in the pretraining corpus: not a test on unseen data.
- Cost: unchanged at inference, 140–210 ms per prediction on a CPU thread and 119 million parameters.
- The recommendation: unchanged. The boosted model is the first replacement for both tasks. Fine-tuned
  Chronos-2 becomes the option to look at if the project accepts a torch-based model in or next to the
  service and the traffic gain is confirmed on more than one month and three junctions; for electricity it
  first needs a test on households outside Low Carbon London.

**What was not shown**

- Traffic conclusions rest on one test month and three junctions with training data, with intervals that
  are not corrected for the number of comparisons.
- No hyper-parameter search beyond the listed variants; training budgets were capped at 2 minutes per run.
  More budget would most likely help the PatchTST-style and EffiCANet-style models on electricity.
- The protocol fits on the training split only. A model going into the service should be refitted on
  training plus validation data; that model was deliberately not scored here.
- Only the one-step task the service solves was studied in depth; the 24-hour-ahead numbers above are a
  first look with fewer candidates.
- Uncertainty estimates (the service publishes intervals) were not evaluated; only point forecasts were.

## Reproducing the tables

Environment: Python 3.12, `pip install -r AI/requirements.txt -r AI/requirements-experiments.txt`
(the runs here used torch 2.5.1 + CUDA 12.1, xgboost 3.2.0, chronos-forecasting 2.2.2 on an RTX 3060 6 GB).
If TensorFlow is installed next to transformers, set `USE_TF=0`. The Chronos weights (2.8 GB) are downloaded
from the Hugging Face hub on first use. Run from the repository root; `TRAFFIC` is the path of `traffic.csv`.

```bash
ALL=persistence,seasonal_naive,shipped,shipped_retrained,xgb,lstm,patchtst,dlinear,tide,efficanet,chronos_bolt,chronos2

# 1. choose variants on the validation split (writes runs/main/<task>/h1/select_*.json)
python -m AI.Experiments.run select --task traffic --traffic-csv "$TRAFFIC" --candidates $ALL
python -m AI.Experiments.run select --task electricity --candidates $ALL

# 2. train the chosen variants with seeds 0, 1, 2 and score the test split once
python -m AI.Experiments.run final --task traffic --traffic-csv "$TRAFFIC" --candidates $ALL
python -m AI.Experiments.run final --task electricity --candidates $ALL

# 3. tables (also written to runs/main/<task>/h1/report.md)
python -m AI.Experiments.run report --task traffic --traffic-csv "$TRAFFIC"
python -m AI.Experiments.run report --task electricity
```

The fine-tuned Chronos-2 of the follow-up needs `peft` (in `requirements-experiments.txt`; with an existing
torch install use `pip install --no-deps peft==0.15.2` so that pip does not replace torch; the runs used
peft 0.15.2 with transformers 4.51.0 and accelerate 1.7.0):

```bash
# three fits per task on the training split, compared on the validation sample
python -m AI.Experiments.run select --task traffic --traffic-csv "$TRAFFIC" --candidates chronos2_finetuned
python -m AI.Experiments.run select --task electricity --candidates chronos2_finetuned

# the chosen variant on the test split: three seeds on traffic, one on electricity (13 minutes of prediction)
python -m AI.Experiments.run final --task traffic --traffic-csv "$TRAFFIC" --candidates chronos2_finetuned
python -m AI.Experiments.run final --task electricity --candidates chronos2_finetuned --seeds 0

# inference time of the Chronos-Bolt sizes on the validation sample only (no test rows)
python -m AI.Experiments.run select --task traffic --traffic-csv "$TRAFFIC" --candidates chronos_bolt --tag timing
python -m AI.Experiments.run select --task electricity --candidates chronos_bolt --tag timing
```

The fitted weights are kept in `AI/Experiments/runs/chronos2-finetuned/` (git-ignored; 5 MB per LoRA fit,
0.5 GB per full fit) and reused when task, configuration, seed and training data match; delete the folder
to fit again.

The runs behind this document were started one candidate at a time (`--candidates lstm`, …) so that no
single run exceeds 15 minutes. `--horizon 24` (traffic) / `--horizon 48` (electricity) gives the direct
24-hour-ahead task; `--tag six-files --selection-tag main --electricity-csv datasets/sample/*.csv` repeats
the final stage on all six sample files with the variants chosen on the first file. Predictions, selections
and run metadata (seeds, configuration, data file names, row counts) are stored under
`AI/Experiments/runs/` (git-ignored).

Tests: `python -m pytest AI/Tests -q` (the `test_experiments_*` files; the torch-dependent ones are skipped
when torch is missing).

## Run notes

- Every candidate was scored on the test split exactly once. Nothing was changed in a candidate after its
  test score was seen.
- The first LSTM selection run on traffic stopped with a CUDA out-of-memory error while predicting the
  validation split in one large batch; the batch size was made dependent on the window length and the
  selection was rerun from scratch. No test data was involved.
- The boosted selection was first started on the CPU; the machine rebooted during the electricity run and
  the selection of both tasks was redone on the GPU before any final run (traffic chose the same variant
  both times).
- Boosted models were trained with XGBoost's GPU histogram method and are used from the CPU; all latencies
  are single predictions on one CPU thread (median of 100 calls; 10 calls for the pretrained models).
- The pretrained models' validation MAE in the tables is on the seeded 20,000-row sample used for their
  selection, not on all validation rows.
- "Parameters" of a boosted model is its number of tree nodes.
- Training of the neural models stops on early stopping, on a limit of 60 evaluation rounds or on a
  wall-clock cap (120 s electricity, 90 s traffic; the cap includes the validation pass after every round).
  Runs that end on the cap (the "Training stopped by" column) see a number of updates that depends on the
  machine and its load, so a rerun with the same seed gives close but not identical numbers; the rounds of
  every run are stored in `final_*.json`. The cap also favours models and window lengths that are cheap per
  update: the choice between a 96-step and a 336-step window is partly a choice of throughput.
- The per-household and per-junction counts and the paired differences quoted in the text come from the
  generated tables ("Entities better than …", "Paired MAE differences", "Test MAE per entity").
- Bootstrap intervals describe the variation over test days for the models as trained; they do not include
  the uncertainty of the selection step, and they are not corrected for the number of candidates compared.

Fine-tuning follow-up:

- The fine-tuned candidate was scored on the test split once per task (traffic: seeds 0, 1, 2; electricity:
  seed 0), after its selection on validation; nothing was changed afterwards. No other candidate was run
  again: their rows come from the stored predictions and did not change.
- Before the three variants were fixed, short probe fits (50–200 steps, LoRA at 1e-5 and all weights at
  1e-6, both tasks) were run and looked at on validation rows only, to get the pipeline working and to find
  batch sizes that fit in memory. No learning rate was picked from them.
- Two library behaviours the probes showed, both handled in `finetuned.py`: the pipeline that
  `Chronos2Pipeline.fit` returns keeps its model in training mode (dropout active) and its forward wrapped
  in the trainer's bf16 autocast, so it does not predict like the checkpoint it saves; the harness discards
  it and loads the saved checkpoint, as it loads the zero-shot weights. And `fit` imports
  `transformers.trainer`, which fails when an unrelated PyPI package named `apex` is installed (it was, on
  this machine); the harness puts an empty stand-in in its place.
- Training ran in bf16 autocast (the library's default on this GPU), prediction in float32. Fits are
  seeded (adapter initialisation and the sampling of training windows); repeating a probe fit with the same
  seed gave the same training loss to the last digit.
- "Peak GPU MiB while training" is `torch.cuda.max_memory_allocated` during the fit. It includes the copy of
  the base model that the library keeps on the GPU (0.5 GB); the desktop session held another 1.3–1.4 GB of
  the 6 GB.
- Single-thread CPU latencies of the 120-million-parameter models vary by about 20 % between runs on this
  machine (other programs were running); the fine-tuned and the zero-shot Chronos-2 are the same network.
- Chronos-Bolt small was timed with the `select` stage under the tag `timing`, on validation rows only.
- The electricity seed check (seeds 1 and 2 of the chosen variant) was run after the final run, by calling
  the candidate's `fit_predict` for the validation split only; it read no test row and changed nothing.
- The six-file and 24-hour reports were regenerated for the two new cost columns; their numbers did not
  change.
