#include "api.hpp"
#include <cmath>
#include <limits>

// Small reference kernels for boundary tests. Keep the three state arrays disjoint.
Result train_step(Tokens ids, Input embedding, Batch target,
                  State weights, State first, State second, int step) {
    const auto [batch, time] = ids.shape();
    const auto [vocab, width] = embedding.shape();
    const auto outputs = weights.shape()[0];
    if (step < 1 || !batch || !time || !width || !outputs ||
        target.shape() != Batch::Shape{batch, time, outputs} ||
        weights.shape()[1] != width || first.shape() != weights.shape() ||
        second.shape() != weights.shape())
        throw std::invalid_argument("incompatible training inputs");

    pycpp::gil_scoped_release release;
    pycpp::Tensor<float, 3> prediction(target.shape());
    pycpp::Tensor<float, 2> grad(weights.shape());
    std::vector<float> row(width);
    double loss = 0;
    for (size_t b = 0; b < batch; ++b) {
        for (size_t t = 0; t < time; ++t) {
            auto token = ids(b,t);
            if (token < 0 || static_cast<size_t>(token) >= vocab)
                throw std::out_of_range("token outside vocabulary");

            double mean = 0, variance = 0;
            for (size_t i = 0; i < width; ++i) mean += embedding(token,i);
            mean /= width;
            for (size_t i = 0; i < width; ++i) {
                double x = embedding(token,i) - mean;
                variance += x*x;
            }
            double scale = 1 / std::sqrt(variance / width + 1e-5);
            for (size_t i = 0; i < width; ++i) row[i] = (embedding(token,i) - mean)*scale;

            for (size_t j = 0; j < outputs; ++j) {
                float dot = 0;
                for (size_t i = 0; i < width; ++i) dot += row[i]*weights(j,i);
                prediction(b,t,j) = dot;
                double error = dot - target(b,t,j);
                loss += error*error;
                float delta = 2*error / prediction.size();
                for (size_t i = 0; i < width; ++i) grad(j,i) += delta*row[i];
            }
        }
    }
    loss /= prediction.size();
    const double bias1 = 1 - std::pow(0.9, step);
    const double bias2 = 1 - std::pow(0.999, step);
    for (size_t j = 0; j < outputs; ++j) {
        for (size_t i = 0; i < width; ++i) {
            auto& m = first(j,i);
            auto& v = second(j,i);
            auto& w = weights(j,i);
            float g = grad(j,i);
            m = 0.9f*m + 0.1f*g;
            v = 0.999f*v + 0.001f*g*g;
            w -= 0.001 * (0.01*w + (m/bias1) / (std::sqrt(v/bias2) + 1e-8));
        }
    }
    return {loss, std::move(prediction), std::move(grad)};
}

pycpp::Tensor<float, 4> causal_scores(Heads q, Heads k) {
    const auto [batch, heads, time, width] = q.shape();
    if (!width || q.shape() != k.shape()) throw std::invalid_argument("incompatible heads");
    pycpp::gil_scoped_release release;
    pycpp::Tensor<float, 4> out({batch, heads, time, time});
    float scale = 1 / std::sqrt(static_cast<float>(width));
    for (size_t b = 0; b < batch; ++b)
        for (size_t h = 0; h < heads; ++h)
            for (size_t t = 0; t < time; ++t)
                for (size_t s = 0; s < time; ++s) {
                    if (s > t) {
                        out(b,h,t,s) = -std::numeric_limits<float>::infinity();
                        continue;
                    }
                    float dot = 0;
                    for (size_t i = 0; i < width; ++i) dot += q(b,h,t,i)*k(b,h,s,i);
                    out(b,h,t,s) = dot*scale;
                }
    return out;
}
