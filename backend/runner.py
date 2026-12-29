import subprocess, sys, tempfile, time, os

NUMPY_SHIM = """
try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    _BACKEND = "PyTorch Native"
except ImportError:
    _BACKEND = "NumPy Mini-Torch"
    import sys, types, math
    import numpy as np
    
    class Tensor:
        def __init__(self, data, dtype=None, requires_grad=False):
            if isinstance(data, Tensor):
                arr = data._data.copy()
            else:
                arr = np.array(data, dtype=dtype if dtype is not None else np.float32)
            if dtype is not None and arr.dtype != dtype:
                arr = arr.astype(dtype)
            self._data = arr
            self.requires_grad = requires_grad
            self.grad = None
    
        @property
        def shape(self): return self._data.shape
        @property
        def ndim(self): return self._data.ndim
        @property
        def dtype(self): return self._data.dtype
        @property
        def T(self): return Tensor(self._data.T, dtype=self._data.dtype)
    
        def size(self, dim=None): return self._data.shape if dim is None else self._data.shape[dim]
        def numel(self): return int(self._data.size)
        def view(self, *s): return Tensor(self._data.reshape(s[0] if len(s)==1 and isinstance(s[0], (tuple,list)) else s), dtype=self._data.dtype)
        def reshape(self, *s): return self.view(*s)
        def unsqueeze(self, dim): return Tensor(np.expand_dims(self._data, axis=dim), dtype=self._data.dtype)
        def squeeze(self, dim=None): return Tensor(np.squeeze(self._data, axis=dim), dtype=self._data.dtype)
        def contiguous(self): return Tensor(np.ascontiguousarray(self._data), dtype=self._data.dtype)
        def transpose(self, d0, d1):
            axes = list(range(self._data.ndim)); axes[d0], axes[d1] = axes[d1], axes[d0]
            return Tensor(np.transpose(self._data, axes), dtype=self._data.dtype)
        def chunk(self, n, dim=-1): return tuple(Tensor(p, dtype=self._data.dtype) for p in np.split(self._data, n, axis=dim))
        def masked_fill(self, mask, val):
            m = mask._data if isinstance(mask, Tensor) else np.array(mask)
            return Tensor(np.where(m.astype(bool), val, self._data), dtype=self._data.dtype)
        def mean(self, dim=None, keepdim=False): return Tensor(np.mean(self._data, axis=dim, keepdims=keepdim), dtype=np.float32)
        def std(self, dim=None, unbiased=False, keepdim=False): return Tensor(np.std(self._data, axis=dim, ddof=1 if unbiased else 0, keepdims=keepdim), dtype=np.float32)
        def var(self, dim=None, unbiased=True, keepdim=False): return Tensor(np.var(self._data, axis=dim, ddof=1 if unbiased else 0, keepdims=keepdim), dtype=np.float32)
        def sum(self, dim=None, keepdim=False): return Tensor(np.sum(self._data, axis=dim, keepdims=keepdim), dtype=self._data.dtype)
        def abs(self): return Tensor(np.abs(self._data), dtype=self._data.dtype)
        def max(self, dim=None, keepdim=False):
            if dim is None: return Tensor(np.max(self._data), dtype=self._data.dtype)
            vals = Tensor(np.max(self._data, axis=dim, keepdims=keepdim), dtype=self._data.dtype)
            idx = Tensor(np.argmax(self._data, axis=dim, keepdims=keepdim), dtype=np.int64)
            return vals, idx
        def min(self, dim=None, keepdim=False):
            if dim is None: return Tensor(np.min(self._data), dtype=self._data.dtype)
            vals = Tensor(np.min(self._data, axis=dim, keepdims=keepdim), dtype=self._data.dtype)
            idx = Tensor(np.argmin(self._data, axis=dim, keepdims=keepdim), dtype=np.int64)
            return vals, idx
        def clamp(self, min=None, max=None):
            lo = min._data if isinstance(min, Tensor) else min
            hi = max._data if isinstance(max, Tensor) else max
            return Tensor(np.clip(self._data, lo, hi), dtype=self._data.dtype)
        def to(self, dtype): return Tensor(self._data.astype(dtype), dtype=dtype)
        def float(self): return self.to(np.float32)
        def item(self): return self._data.item()
        def any(self): return bool(np.any(self._data))
        def clone(self): return Tensor(self._data.copy(), dtype=self._data.dtype)
        def numpy(self): return self._data
        def backward(self): self.grad = Tensor(np.ones_like(self._data))
    
        def _u(self, o): return o._data if isinstance(o, Tensor) else o
        def __matmul__(self, o): return Tensor(self._data @ self._u(o))
        def __add__(self, o): return Tensor(self._data + self._u(o))
        def __radd__(self, o): return Tensor(self._u(o) + self._data)
        def __sub__(self, o): return Tensor(self._data - self._u(o))
        def __rsub__(self, o): return Tensor(self._u(o) - self._data)
        def __mul__(self, o): return Tensor(self._data * self._u(o))
        def __rmul__(self, o): return Tensor(self._u(o) * self._data)
        def __truediv__(self, o): return Tensor(self._data / self._u(o))
        def __rtruediv__(self, o): return Tensor(self._u(o) / self._data)
        def __pow__(self, o): return Tensor(self._data ** self._u(o))
        def __float__(self): return float(self._data.item())
        def float(self): return Tensor(self._data.astype(np.float32))
        def __ge__(self, o): return Tensor((self._data >= self._u(o)).astype(np.float32))
        def __neg__(self): return Tensor(-self._data, dtype=self._data.dtype)
        def __eq__(self, o): return Tensor(self._data == self._u(o), dtype=bool)
        def __lt__(self, o): return bool(np.all(self._data < self._u(o)))
        def __gt__(self, o): return bool(np.all(self._data > self._u(o)))
        def __getitem__(self, idx):
            r = self._data[idx]
            return Tensor(r, dtype=self._data.dtype) if isinstance(r, np.ndarray) else r
        def __setitem__(self, idx, val):
            self._data[idx] = val._data if isinstance(val, Tensor) else val
    
    torch = types.ModuleType("torch")
    torch.Tensor = Tensor
    torch.int8, torch.uint8, torch.float32, torch.long = np.int8, np.uint8, np.float32, np.int64
    torch.tensor = lambda d, dtype=None: Tensor(d, dtype=dtype)
    torch.ones = lambda *s: Tensor(np.ones(s[0] if len(s)==1 and isinstance(s[0], tuple) else s, dtype=np.float32))
    torch.zeros = lambda *s: Tensor(np.zeros(s[0] if len(s)==1 and isinstance(s[0], tuple) else s, dtype=np.float32))
    torch.randn = lambda *s: Tensor(np.random.randn(*(s[0] if len(s)==1 and isinstance(s[0], tuple) else s)).astype(np.float32))
    torch.randn_like = lambda t: Tensor(np.random.randn(*t.shape).astype(np.float32))
    torch.zeros_like = lambda t: Tensor(np.zeros_like(t._data), dtype=t.dtype)
    torch.arange = lambda *a, dtype=np.float32: Tensor(np.arange(*a, dtype=dtype), dtype=dtype)
    torch.linspace = lambda start, end, steps: Tensor(np.linspace(start, end, steps, dtype=np.float32), dtype=np.float32)
    torch.cumprod = lambda t, dim=0: Tensor(np.cumprod(t._data, axis=dim), dtype=t.dtype)
    torch.tril = lambda t: Tensor(np.tril(t._data), dtype=t.dtype)
    torch.sqrt = lambda t: Tensor(np.sqrt(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.exp = lambda t: Tensor(np.exp(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.log = lambda t: Tensor(np.log(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.sin = lambda t: Tensor(np.sin(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.cos = lambda t: Tensor(np.cos(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.tanh = lambda t: Tensor(np.tanh(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.sigmoid = lambda t: Tensor(1.0 / (1.0 + np.exp(-np.clip(t._data if isinstance(t, Tensor) else t, -30, 30))), dtype=np.float32)
    torch.round = lambda t: Tensor(np.round(t._data if isinstance(t, Tensor) else t), dtype=np.float32)
    torch.clamp = lambda t, min=None, max=None: (t if isinstance(t, Tensor) else Tensor(t)).clamp(min=min, max=max)
    torch.min = lambda a, b: Tensor(np.minimum(a._data if isinstance(a, Tensor) else a, b._data if isinstance(b, Tensor) else b))
    torch.cat = lambda ts, dim=0: Tensor(np.concatenate([t._data for t in ts], axis=dim), dtype=ts[0].dtype)
    torch.stack = lambda ts, dim=0: Tensor(np.stack([t._data for t in ts], axis=dim), dtype=ts[0].dtype)
    torch.isnan = lambda t: Tensor(np.isnan(t._data), dtype=bool)
    torch.allclose = lambda a, b, atol=1e-4, rtol=1e-3: bool(np.allclose(a._data if isinstance(a, Tensor) else a, b._data if isinstance(b, Tensor) else b, atol=atol, rtol=rtol))
    def _topk(t, k, dim=-1):
        idx = np.argsort(-t._data, axis=dim)
        slc = [slice(None)] * t._data.ndim; slc[dim] = slice(0, k)
        ik = idx[tuple(slc)]
        return Tensor(np.take_along_axis(t._data, ik, axis=dim)), Tensor(ik, dtype=np.int64)
    torch.topk = _topk
    
    nn = types.ModuleType("torch.nn")
    class Module:
        def __init__(self): pass
        def __call__(self, *a, **kw): return self.forward(*a, **kw)
        def parameters(self):
            params = []
            for v in self.__dict__.values():
                if isinstance(v, Parameter): params.append(v)
                elif isinstance(v, Module): params.extend(v.parameters())
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, Module): params.extend(item.parameters())
            return params
    class Parameter(Tensor):
        def __init__(self, d, requires_grad=True): super().__init__(d, requires_grad=requires_grad)
    class Linear(Module):
        def __init__(self, i, o, bias=True):
            self.weight = Parameter(np.random.randn(o, i).astype(np.float32) / math.sqrt(i))
            self.bias = Parameter(np.zeros(o, dtype=np.float32)) if bias else None
        def forward(self, x):
            out = x._data @ self.weight._data.T
            return Tensor(out + self.bias._data if self.bias is not None else out)
    class Conv2d(Module):
        def __init__(self, ic, oc, k, stride=1, padding=0, bias=True):
            self.stride, self.weight = stride, Parameter(np.random.randn(oc, ic, k, k).astype(np.float32) * 0.05)
        def forward(self, x):
            x_s = x._data[:, :, ::self.stride, ::self.stride]
            w_c = self.weight._data[:, :, self.weight.shape[2]//2, self.weight.shape[3]//2]
            return Tensor(np.einsum("bchw,oc->bohw", x_s, w_c))
    class BatchNorm2d(Module):
        def __init__(self, c): pass
        def forward(self, x):
            m, v = x._data.mean(axis=(0,2,3), keepdims=True), x._data.var(axis=(0,2,3), keepdims=True)
            return Tensor((x._data - m) / np.sqrt(v + 1e-5))
    class LayerNorm(Module):
        def __init__(self, d, eps=1e-5):
            self.eps = eps; self.weight = Parameter(np.ones(d, dtype=np.float32)); self.bias = Parameter(np.zeros(d, dtype=np.float32))
        def forward(self, x):
            m = x._data.mean(axis=-1, keepdims=True); v = x._data.var(axis=-1, keepdims=True)
            return Tensor(self.weight._data * (x._data - m) / np.sqrt(v + self.eps) + self.bias._data)
    class ReLU(Module):
        def __init__(self, inplace=False): pass
        def forward(self, x): return Tensor(np.maximum(0.0, x._data))
    class Sequential(Module):
        def __init__(self, *layers): self.layers = list(layers)
        def forward(self, x):
            for l in self.layers: x = l(x)
            return x
    class ModuleList(list): pass
    
    nn.Module, nn.Parameter, nn.Linear, nn.Conv2d, nn.BatchNorm2d, nn.LayerNorm, nn.ReLU, nn.Sequential, nn.ModuleList = Module, Parameter, Linear, Conv2d, BatchNorm2d, LayerNorm, ReLU, Sequential, ModuleList
    
    F = types.ModuleType("torch.nn.functional")
    def _softmax(x, dim=-1):
        m = np.max(x._data, axis=dim, keepdims=True); e = np.exp(x._data - m)
        return Tensor(e / np.sum(e, axis=dim, keepdims=True))
    F.softmax = _softmax
    F.relu = lambda x: Tensor(np.maximum(0.0, x._data))
    F.mse_loss = lambda a, b: Tensor(np.mean((a._data - b._data) ** 2), dtype=np.float32)
    nn.functional = F; torch.nn = nn
    sys.modules["torch"], sys.modules["torch.nn"], sys.modules["torch.nn.functional"] = torch, nn, F
"""

def execute_submission(user_code: str, unit_tests: str, timeout_sec: int = 5) -> dict:
    script = NUMPY_SHIM + "\nimport math\n\n" + user_code + "\n\n" + unit_tests + "\nprint('ALL_TESTS_PASSED', _BACKEND)\n"
    t0 = time.perf_counter()
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        tf.write(script)
        tmp_path = tf.name
    try:
        proc = subprocess.run([sys.executable, tmp_path], capture_output=True, text=True, timeout=timeout_sec)
        runtime_ms = max(1, int((time.perf_counter() - t0) * 1000))
        if proc.returncode == 0 and "ALL_TESTS_PASSED" in proc.stdout:
            return {"passed": True, "runtime_ms": runtime_ms, "output": proc.stdout.strip()}
        err_out = (proc.stderr or proc.stdout or "Assertion failed").strip()
        return {"passed": False, "runtime_ms": runtime_ms, "output": err_out[-1200:]}
    except subprocess.TimeoutExpired:
        return {"passed": False, "runtime_ms": timeout_sec * 1000, "output": f"Execution timed out after {timeout_sec}s"}
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
