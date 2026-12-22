#pragma once
#include "tools/pycpp.hpp"

using Tokens = pycpp::TensorView<const int64_t, 2>;
using Input = pycpp::TensorView<const float, 2>;
using State = pycpp::TensorView<float, 2>;
using Heads = pycpp::TensorView<const float, 4>;
using Batch = pycpp::TensorView<const float, 3>;
using Result = std::tuple<double, pycpp::Tensor<float, 3>, pycpp::Tensor<float, 2>>;

// Only the projection is trained. Its weights and moments live in Python.
Result train_step(Tokens ids, Input embedding, Batch target,
                  State weights, State first, State second, int step);

// Q and K can be transposed views into an interleaved QKV allocation.
pycpp::Tensor<float, 4> causal_scores(Heads q, Heads k);
