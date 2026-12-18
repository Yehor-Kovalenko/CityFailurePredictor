"""
EffiCANet-style candidate (Zhou et al., "EffiCANet: Efficient Time Series Forecasting with
Convolutional Attention", arXiv:2411.04669). Tensors are (batch, variables M, channels D,
patches N). The "variables" are the channels of one series (its values, the values one day
and one week before the predicted step, and the clock), so the model serves any household
or junction on its own. RESULTS.md lists what this version keeps and what it simplifies.
"""

import math

import torch
import torch.nn.functional as F
from torch import nn

from AI.Experiments.neural import fit_predict_windows

OWN_CHANNELS = "value+clock+seasonal"

# lookback, patch, stride, large kernel K, dilation d. K is kept near half the patch count;
# the paper's K=55, d=5 assumes far longer inputs than one-step forecasting needs.
SHAPES = {
    "electricity": {
        "short": {"lookback": 96, "patch": 8, "stride": 4, "large_kernel": 13, "dilation": 2},
        "week": {"lookback": 336, "patch": 16, "stride": 8, "large_kernel": 25, "dilation": 3},
    },
    "traffic": {
        "short": {"lookback": 48, "patch": 4, "stride": 2, "large_kernel": 13, "dilation": 2},
        "week": {"lookback": 168, "patch": 8, "stride": 4, "large_kernel": 25, "dilation": 3},
    },
}


class TemporalLargeKernelDecomposedConv(nn.Module):
    """A depth-wise conv (2d-1) followed by a depth-wise dilated conv (ceil(K/d), dilation d), summed."""

    def __init__(self, channels: int, large_kernel: int, dilation: int):
        super().__init__()

        local_kernel = 2 * dilation - 1
        dilated_kernel = math.ceil(large_kernel / dilation)
        dilated_kernel += 1 - dilated_kernel % 2

        self.local = nn.Conv1d(channels, channels, local_kernel, padding=local_kernel // 2, groups=channels)
        self.dilated = nn.Conv1d(
            channels,
            channels,
            dilated_kernel,
            padding=dilation * (dilated_kernel - 1) // 2,
            dilation=dilation,
            groups=channels,
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        local = self.local(x)

        return self.dilated(local) + local


class WindowMix(nn.Module):
    """
    A kernel-1 group convolution over (window x variables) entries, one group per window:
    the same maths as nn.Conv1d(groups * width, groups * width, 1, groups=groups) applied
    along the channel axis, written as a batched matrix product because cuDNN is slow on it.
    """

    def __init__(self, groups: int, width: int):
        super().__init__()

        bound = 1.0 / math.sqrt(width)
        self.weight = nn.Parameter(torch.empty(groups, width, width).uniform_(-bound, bound))
        self.bias = nn.Parameter(torch.empty(groups, width, 1).uniform_(-bound, bound))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """x: (batch, groups, width, channels)."""

        return torch.matmul(self.weight, x) + self.bias


class InterVariableGroupConv(nn.Module):
    """
    Mixes all variables inside non-overlapping windows of `window` patches with a kernel-1
    group convolution, once on the plain grid and once on a grid shifted by half a window.
    """

    def __init__(self, n_vars: int, dim: int, n_patches: int, window: int):
        super().__init__()

        tail = (-n_patches) % window
        self.window = window
        self.plain_pad = (0, tail)
        self.shift_pad = (window // 2, window - window // 2 + tail)

        self.plain_mix = WindowMix((n_patches + sum(self.plain_pad)) // window, window * n_vars)
        self.shift_mix = WindowMix((n_patches + sum(self.shift_pad)) // window, window * n_vars)
        self.merge = nn.Conv1d(n_vars * dim, n_vars * dim, 1, groups=n_vars)

    def _mix(self, x: torch.Tensor, pad, mix: WindowMix) -> torch.Tensor:
        batch, n_vars, dim, n_patches = x.shape

        x = F.pad(x, pad)
        padded = x.shape[-1]
        x = x.permute(0, 3, 1, 2).reshape(batch, padded // self.window, self.window * n_vars, dim)
        x = mix(x).reshape(batch, padded, n_vars, dim).permute(0, 2, 3, 1)

        return x[..., pad[0]:pad[0] + n_patches]

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        batch, n_vars, dim, n_patches = x.shape
        mixed = self._mix(x, self.plain_pad, self.plain_mix) + self._mix(x, self.shift_pad, self.shift_mix)

        return self.merge(mixed.reshape(batch, n_vars * dim, n_patches)).reshape(batch, n_vars, dim, n_patches)


class GlobalTemporalVariableAttention(nn.Module):
    """Squeeze-and-excitation gates over time (pooled over variables) and over variables (pooled over time)."""

    def __init__(self, dim: int, reduction: int):
        super().__init__()

        hidden = max(dim // reduction, 4)
        self.temporal = nn.Sequential(nn.Conv1d(dim, hidden, 1), nn.ReLU(), nn.Conv1d(hidden, dim, 1), nn.Sigmoid())
        self.variable = nn.Sequential(nn.Linear(dim, hidden), nn.ReLU(), nn.Linear(hidden, dim), nn.Sigmoid())

    def forward(self, y: torch.Tensor) -> torch.Tensor:
        temporal = self.temporal(y.mean(dim=1)).unsqueeze(1)
        variable = self.variable(y.mean(dim=3)).unsqueeze(-1)

        return temporal * variable * y


class EffiCANetBlock(nn.Module):
    def __init__(self, n_vars, dim, n_patches, large_kernel, dilation, window, reduction, feedback):
        super().__init__()

        if feedback not in ("multiplicative", "residual"):
            raise ValueError(f"Unknown feedback {feedback!r}")

        self.feedback = feedback
        self.temporal = TemporalLargeKernelDecomposedConv(n_vars * dim, large_kernel, dilation)
        self.inter_variable = InterVariableGroupConv(n_vars, dim, n_patches, window)
        self.attention = GlobalTemporalVariableAttention(dim, reduction)

    def forward(self, z: torch.Tensor) -> torch.Tensor:
        batch, n_vars, dim, n_patches = z.shape

        y = self.temporal(z.reshape(batch, n_vars * dim, n_patches)).reshape(batch, n_vars, dim, n_patches)
        y = self.attention(self.inter_variable(y))

        if self.feedback == "multiplicative":
            return torch.sigmoid(y) * z

        return z + y


class EffiCANet(nn.Module):
    """Input (batch, variables, lookback); output one value for each of the first `n_targets` variables."""

    def __init__(
        self,
        n_vars: int,
        lookback: int,
        n_targets: int = 1,
        dim: int = 32,
        blocks: int = 2,
        patch: int = 8,
        stride: int = 4,
        large_kernel: int = 13,
        dilation: int = 2,
        window: int = 4,
        reduction: int = 4,
        feedback: str = "multiplicative",
    ):
        super().__init__()

        if lookback % stride or patch < stride:
            raise ValueError("lookback must be a multiple of stride and patch >= stride")

        self.n_vars, self.dim, self.n_targets = n_vars, dim, n_targets
        self.n_patches = lookback // stride
        self.stem_pad = patch - stride

        self.stem = nn.Conv1d(n_vars, n_vars * dim, patch, stride=stride, groups=n_vars)
        self.blocks = nn.ModuleList([
            EffiCANetBlock(n_vars, dim, self.n_patches, large_kernel, dilation, window, reduction, feedback)
            for _ in range(blocks)
        ])
        self.head = nn.Linear(dim * self.n_patches, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        batch = x.shape[0]

        z = self.stem(F.pad(x, (0, self.stem_pad), mode="replicate"))
        z = z.reshape(batch, self.n_vars, self.dim, self.n_patches)

        for block in self.blocks:
            z = block(z)

        return self.head(z[:, :self.n_targets].flatten(start_dim=2)).squeeze(-1)


def variants(task_name: str, horizon: int = 1) -> dict:
    """Input length and the form of the block's feedback (the paper multiplies, a plain residual adds)."""

    return {
        f"{shape}/{feedback}": {
            "shape": shape,
            "feedback": feedback,
            "lookback": SHAPES[task_name][shape]["lookback"],
            "channels": OWN_CHANNELS,
        }
        for shape in SHAPES[task_name]
        for feedback in ("multiplicative", "residual")
    }


def fit_predict(context, config, seed, splits=("val",)):
    shape = SHAPES[context.panel.task.name][config["shape"]]

    def build(channels, lookback):
        return EffiCANet(n_vars=channels, feedback=config["feedback"], **shape)

    return fit_predict_windows(context, build, config, seed, splits)
