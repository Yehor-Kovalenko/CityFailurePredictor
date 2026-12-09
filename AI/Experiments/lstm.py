"""LSTM candidate: one global model per task over a window of the series' own channels."""

import torch
from torch import nn

from AI.Experiments.neural import CHANNEL_SETS, fit_predict_windows, window_grid


class LSTMForecaster(nn.Module):
    """Input (batch, channels, lookback); output the scaled change from the last known value."""

    def __init__(self, input_channels: int, hidden: int = 64, layers: int = 1):
        super().__init__()

        self.lstm = nn.LSTM(input_channels, hidden, num_layers=layers, batch_first=True)
        self.head = nn.Sequential(nn.Linear(hidden, hidden), nn.ReLU(), nn.Linear(hidden, 1))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        output, _ = self.lstm(x.transpose(1, 2))

        return self.head(output[:, -1, :])


def variants(task_name: str, horizon: int = 1) -> dict:
    return window_grid(task_name, channel_sets=tuple(CHANNEL_SETS))


def fit_predict(context, config, seed, splits=("val",)):
    return fit_predict_windows(context, lambda channels, lookback: LSTMForecaster(channels), config, seed, splits)
