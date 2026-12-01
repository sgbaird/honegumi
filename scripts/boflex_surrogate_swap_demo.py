"""
Minimal reproduction of BoFlex's surrogate- and acquisition-swappable
Bayesian optimization loop (https://github.com/AbolhasaniLab/BoFlex).

The three surrogates (GP, Random Forest, Ensemble Neural Network) are exposed
through a single BoTorch ``Model`` interface, so the BO loop is identical
regardless of which surrogate (or acquisition function) is selected. This is
the core idea behind BoFlex: make the surrogate and acquisition function
interchangeable "plug-ins" of one BoTorch backend.
"""

import time
import warnings

import numpy as np
import torch
from botorch.acquisition import qUpperConfidenceBound
from botorch.acquisition.logei import qLogExpectedImprovement
from botorch.fit import fit_gpytorch_mll
from botorch.models import SingleTaskGP
from botorch.models.ensemble import EnsembleModel
from botorch.models.transforms.outcome import Standardize
from botorch.optim.optimize import optimize_acqf
from botorch.utils.transforms import normalize, unnormalize
from gpytorch.mlls import ExactMarginalLogLikelihood
from sklearn.ensemble import RandomForestRegressor
from torch import nn

warnings.filterwarnings("ignore")
torch.set_default_dtype(torch.double)


# --- Surrogate 1: Gaussian Process (BoTorch SingleTaskGP) ------------------
def make_gp(train_X, train_Y, bounds):
    model = SingleTaskGP(
        normalize(train_X, bounds), train_Y, outcome_transform=Standardize(m=1)
    )
    fit_gpytorch_mll(ExactMarginalLogLikelihood(model.likelihood, model))
    return model


# --- Surrogate 2: Ensemble of Random Forests (sklearn) ---------------------
class RandomForestSurrogate(EnsembleModel):
    def __init__(self, num_outputs=1, n_estimators=100, seed=0):
        super().__init__()
        self._num_outputs = num_outputs
        self.rf = RandomForestRegressor(n_estimators=n_estimators, random_state=seed)

    def fit(self, X, y, bounds):
        self.Y_mean, self.Y_std = y.mean(0), y.std(0).clamp(min=1e-6)
        yz = (y - self.Y_mean) / self.Y_std
        self.rf.fit(normalize(X, bounds).numpy(), yz.numpy().ravel())
        return self

    def forward(self, X):
        flat = X.reshape(-1, X.shape[-1]).numpy()
        preds = np.stack([t.predict(flat) for t in self.rf.estimators_], 0)
        preds = torch.from_numpy(preds).unsqueeze(-1)  # (s, b*q, m)
        preds = preds.reshape(preds.shape[0], *X.shape[:-1], 1)  # (s, ..., q, m)
        preds = preds.movedim(0, -3)  # (..., s, q, m)
        return preds * self.Y_std + self.Y_mean


# --- Surrogate 3: Ensemble Neural Network (small MLP ensemble) -------------
class _MLP(nn.Module):
    def __init__(self, d, hidden, m=1):
        super().__init__()
        layers, prev = [], d
        for h in hidden:
            layers += [nn.Linear(prev, h), nn.ReLU()]
            prev = h
        layers += [nn.Linear(prev, m)]
        self.net = nn.Sequential(*layers)

    def forward(self, x):
        return self.net(x)


class EnsembleNNSurrogate(EnsembleModel):
    def __init__(self, input_dim, num_outputs=1, num_models=5, seed=0):
        super().__init__()
        self._num_outputs = num_outputs
        g = torch.Generator().manual_seed(seed)
        sizes = torch.randint(32, 128, (num_models, 2), generator=g).tolist()
        self.nets = nn.ModuleList([_MLP(input_dim, s, num_outputs) for s in sizes])

    def fit(self, X, y, bounds, epochs=150, lr=1e-2):
        Xn = normalize(X, bounds)
        self.Y_mean, self.Y_std = y.mean(0), y.std(0).clamp(min=1e-6)
        yz = (y - self.Y_mean) / self.Y_std
        for net in self.nets:
            opt = torch.optim.Adam(net.parameters(), lr=lr)
            idx = torch.randint(0, len(Xn), (len(Xn),))  # bootstrap
            for _ in range(epochs):
                opt.zero_grad()
                loss = nn.functional.mse_loss(net(Xn[idx]), yz[idx])
                loss.backward()
                opt.step()
        return self

    def forward(self, X):
        preds = torch.stack([net(X) for net in self.nets], 0)  # (s, ..., q, m)
        preds = preds.movedim(0, -3)  # (..., s, q, m)
        return preds * self.Y_std + self.Y_mean


# --- Unified factories: this is the "swap-out" surface ---------------------
def make_surrogate(name, train_X, train_Y, bounds, seed):
    if name == "GP":
        return make_gp(train_X, train_Y, bounds)
    if name == "RF":
        return RandomForestSurrogate(seed=seed).fit(train_X, train_Y, bounds)
    if name == "ENN":
        return EnsembleNNSurrogate(train_X.shape[-1], seed=seed).fit(
            train_X, train_Y, bounds
        )
    raise ValueError(name)


def make_acqf(name, model, best_f):
    if name == "qLogEI":
        return qLogExpectedImprovement(model=model, best_f=best_f)
    if name == "qUCB":
        return qUpperConfidenceBound(model=model, beta=2.0)
    raise ValueError(name)


# --- Benchmark: negative Branin (maximize); smooth multimodal regime -------
# Per BoFlex, GPs remain highly competitive in smoother regimes. Branin is the
# same test function Honegumi's generated scripts use.
def objective(X):  # X: (..., 2) in original space; maximize
    x1, x2 = X[..., 0], X[..., 1]
    y = (
        (x2 - 5.1 / (4 * np.pi**2) * x1**2 + 5.0 / np.pi * x1 - 6.0) ** 2
        + 10 * (1 - 1.0 / (8 * np.pi)) * torch.cos(x1)
        + 10
    )
    return (-y).unsqueeze(-1)  # negate so the task is maximization


BRANIN_MAX = -0.397887  # known optimum of negative Branin


def run_campaign(surrogate, acqf_name, seed, n_init=8, n_iter=18):
    torch.manual_seed(seed)
    np.random.seed(seed)
    bounds = torch.tensor([[-5.0, 0.0], [10.0, 15.0]])
    norm_bounds = torch.tensor([[0.0, 0.0], [1.0, 1.0]])
    train_X = unnormalize(torch.rand(n_init, 2), bounds)
    train_Y = objective(train_X)
    best = [train_Y.max().item()]
    grad = surrogate != "RF"
    for i in range(n_iter):
        model = make_surrogate(surrogate, train_X, train_Y, bounds, seed=i)
        acqf = make_acqf(acqf_name, model, best_f=train_Y.max().item())
        cand_n, _ = optimize_acqf(
            acq_function=acqf,
            bounds=norm_bounds,
            q=1,
            num_restarts=5,
            raw_samples=128,
            options=None if grad else {"with_grad": False},
        )
        cand = unnormalize(cand_n, bounds)
        y = objective(cand)
        train_X = torch.cat([train_X, cand])
        train_Y = torch.cat([train_Y, y])
        best.append(train_Y.max().item())
    return best


if __name__ == "__main__":
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    seeds = [0, 1, 2]
    surrogates = ["GP", "RF", "ENN"]
    acqf_name = "qLogEI"

    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5), dpi=130)

    # Panel 1: surrogate swap-out (fixed acqf = qLogEI)
    for s in surrogates:
        curves = []
        for seed in seeds:
            t0 = time.time()
            curves.append(run_campaign(s, acqf_name, seed))
            print(
                f"{s:3s} qLogEI seed {seed}: {time.time()-t0:5.1f}s "
                f"final best={curves[-1][-1]:.3f}"
            )
        curves = np.array(curves)
        mean, se = curves.mean(0), curves.std(0) / np.sqrt(len(seeds))
        x = np.arange(curves.shape[1])
        axes[0].plot(x, mean, marker="o", ms=3, label=s)
        axes[0].fill_between(x, mean - se, mean + se, alpha=0.15)
    axes[0].axhline(BRANIN_MAX, ls="--", c="k", lw=1, label="global max")
    axes[0].set_title("Surrogate swap-out (acqf = qLogEI)")
    axes[0].set_xlabel("BO iteration")
    axes[0].set_ylabel("Best objective found")
    axes[0].legend()
    axes[0].grid(alpha=0.3)

    # Panel 2: acquisition swap-out (fixed surrogate = GP)
    for a in ["qLogEI", "qUCB"]:
        curves = np.array([run_campaign("GP", a, seed) for seed in seeds])
        mean = curves.mean(0)
        x = np.arange(curves.shape[1])
        axes[1].plot(x, mean, marker="s", ms=3, label=a)
    axes[1].axhline(BRANIN_MAX, ls="--", c="k", lw=1, label="global max")
    axes[1].set_title("Acquisition swap-out (surrogate = GP)")
    axes[1].set_xlabel("BO iteration")
    axes[1].set_ylabel("Best objective found")
    axes[1].legend()
    axes[1].grid(alpha=0.3)

    fig.tight_layout()
    out = "reports/figures/boflex_surrogate_swap_demo.png"
    fig.savefig(out, bbox_inches="tight")
    print(f"saved {out}")
