"""Small deterministic CPU checks against PyTorch. Requires NumPy and PyTorch."""
import math
import numpy as np
import torch
import torch.nn.functional as F
import cpp


def wrap(buf):
    # NumPy and PyTorch keep the original C++ allocation alive.
    return torch.from_numpy(np.asarray(buf))


def main():
    torch.manual_seed(42)
    torch.set_num_threads(1)
    ids = torch.randint(0, 128, (4, 12), dtype=torch.int64)
    embedding = torch.randn(128, 32)
    target = torch.randn(4, 12, 16)
    w = torch.randn(16, 32) * .1
    first = torch.zeros_like(w)
    second = torch.zeros_like(w)
    ref = w.clone().requires_grad_()
    optimizer = torch.optim.AdamW([ref], lr=.001, weight_decay=.01, foreach=False)
    features = F.layer_norm(F.embedding(ids, embedding), (32,))
    for step in range(1, 4):
        loss, pred, grad = cpp.train_step(ids, embedding, target, w, first, second, step)
        optimizer.zero_grad()
        prediction = F.linear(features, ref)
        expected = F.mse_loss(prediction, target)
        expected.backward()
        optimizer.step()
        state = optimizer.state[ref]
        for got, want in [(torch.tensor(loss), expected), (wrap(pred), prediction),
                          (wrap(grad), ref.grad), (w, ref), (first, state['exp_avg']),
                          (second, state['exp_avg_sq'])]:
            torch.testing.assert_close(got, want, atol=2e-6, rtol=2e-5)
        print(f'step {step}  loss {loss:.8f}  max |gradient error| '
              f'{(wrap(grad)-ref.grad).abs().max().item():.3g}  '
              f'max |weight error| {(w-ref.detach()).abs().max().item():.3g}')

    q, k, v = torch.randn(4, 12, 3, 4, 8).unbind(2)
    q, k, v = [x.transpose(1, 2) for x in (q, k, v)]
    scores = wrap(cpp.causal_scores(q, k))
    expected = (q @ k.transpose(-1, -2)) / math.sqrt(q.shape[-1])
    expected.masked_fill_(torch.ones(12, 12, dtype=torch.bool).triu(1), -torch.inf)
    torch.testing.assert_close(scores, expected)
    torch.testing.assert_close(scores.softmax(-1) @ v, F.scaled_dot_product_attention(q, k, v, is_causal=True))
    print('Causal attention on strided Q/K/V passed')


if __name__ == '__main__':
    main()
