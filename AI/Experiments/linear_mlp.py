"""
The linear and MLP candidates.

DLinear (Zeng et al., "Are Transformers Effective for Time Series Forecasting?", AAAI 2023):
the window is split into a moving-average trend and a remainder, and each part goes through
one linear layer.

TiDE-style (Das et al., "Long-term Forecasting with TiDE", TMLR 2023): a dense encoder of
residual MLP blocks over the flattened window plus a linear skip connection from the window to
the output. With a single output step the paper's temporal decoder reduces to the last block.
"""

import torch
import torch.nn.functional as F
from torch import nn

from AI.Experiments.neural import fit_predict_windows, window_grid


class DLinear(nn.Module):
    """Input (batch, channels, lookback); output the scaled change from the last known value."""

    def __init__(self, input_channels: int, lookback: int, kernel: int = 25):
        super().__init__()

        self.kernel = min(kernel, lookback // 2 * 2 - 1)
        self.trend = nn.Linear(input_channels * lookback, 1)
        self.remainder = nn.Linear(input_channels * lookback, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        half = self.kernel // 2
        trend = F.avg_pool1d(F.pad(x, (half, half), mode="replicate"), self.kernel, stride=1)

        return self.trend(trend.flatten(start_dim=1)) + self.remainder((x - trend).flatten(start_dim=1))


class ResidualBlock(nn.Module):
    def __init__(self, inputs: int, outputs: int, hidden: int, dropout: float):
        super().__init__()

        self.dense = nn.Sequential(nn.Linear(inputs, hidden), nn.ReLU(), nn.Linear(hidden, outputs),
                                   nn.Dropout(dropout))
        self.skip = nn.Linear(inputs, outputs)
        self.norm = nn.LayerNorm(outputs)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.norm(self.dense(x) + self.skip(x))


class TiDE(nn.Module):
    """Input (batch, channels, lookback); output the scaled change from the last known value."""

    def __init__(self, input_channels: int, lookback: int, hidden: int = 128, blocks: int = 2, dropout: float = 0.1):
        super().__init__()

        width = input_channels * lookback
        self.encoder = nn.Sequential(
            ResidualBlock(width, hidden, hidden, dropout),
            *[ResidualBlock(hidden, hidden, hidden, dropout) for _ in range(blocks - 1)],
        )
        self.decoder = nn.Linear(hidden, 1)
        self.linear_skip = nn.Linear(width, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        flat = x.flatten(start_dim=1)

        return self.decoder(self.encoder(flat)) + self.linear_skip(flat)


def variants(task_name: str, horizon: int = 1) -> dict:
    return window_grid(task_name)


def fit_predict_dlinear(context, config, seed, splits=("val",)):
    return fit_predict_windows(context, DLinear, config, seed, splits)


def fit_predict_tide(context, config, seed, splits=("val",)):
    return fit_predict_windows(context, TiDE, config, seed, splits)
