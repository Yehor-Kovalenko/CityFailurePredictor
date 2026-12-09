"""
PatchTST-style candidate (Nie et al., "A Time Series is Worth 64 Words", ICLR 2023): the window
is cut into overlapping patches, the patches are the tokens of a small Transformer encoder and
a linear head reads the flattened tokens. One model for all series; a series only ever sees
its own window. Unlike the paper, the optional seasonal and clock channels of the same series
are embedded together with the value patch instead of being treated as independent series.
"""

import torch
from torch import nn

from AI.Experiments.neural import fit_predict_windows, window_grid

PATCHES = {"electricity": {96: (8, 4), 336: (16, 8)}, "traffic": {48: (8, 4), 168: (16, 8)}}


class PatchTST(nn.Module):
    """Input (batch, channels, lookback); output the scaled change from the last known value."""

    def __init__(self, input_channels: int, lookback: int, patch: int, stride: int, dim: int = 64,
                 heads: int = 4, layers: int = 2, dropout: float = 0.1):
        super().__init__()

        if (lookback - patch) % stride:
            raise ValueError("The patches must cover the window exactly")

        self.patch, self.stride = patch, stride
        n_patches = (lookback - patch) // stride + 1

        self.embed = nn.Linear(input_channels * patch, dim)
        self.position = nn.Parameter(torch.zeros(1, n_patches, dim))
        nn.init.normal_(self.position, std=0.02)

        layer = nn.TransformerEncoderLayer(dim, heads, dim_feedforward=2 * dim, dropout=dropout,
                                           batch_first=True, norm_first=True)
        self.encoder = nn.TransformerEncoder(layer, layers, enable_nested_tensor=False)
        self.norm = nn.LayerNorm(dim)
        self.head = nn.Linear(n_patches * dim, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        patches = x.unfold(2, self.patch, self.stride)
        tokens = patches.permute(0, 2, 1, 3).flatten(start_dim=2)
        encoded = self.norm(self.encoder(self.embed(tokens) + self.position))

        return self.head(encoded.flatten(start_dim=1))


def variants(task_name: str, horizon: int = 1) -> dict:
    return window_grid(task_name)


def fit_predict(context, config, seed, splits=("val",)):
    patches = PATCHES[context.panel.task.name]

    def build(channels, lookback):
        patch, stride = patches[lookback]

        return PatchTST(channels, lookback, patch, stride)

    return fit_predict_windows(context, build, config, seed, splits)
