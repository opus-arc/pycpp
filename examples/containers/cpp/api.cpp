#include "api.hpp"
#include <cstdlib>
#include <limits>
#include <new>

void Dict::grow() {
    // Reduce early rehashes, then switch to doubling to limit peak memory.
    const unsigned step = table.size() < (1024 * 1024) / sizeof(Slot) ? 2u : 1u;
    if (table.size() > (table.max_size() >> step))
        throw std::length_error("dictionary capacity exceeded");
    const unsigned next_shift = table.empty() ? 60u : shift - step;
    std::vector<Slot> next(table.empty() ? 16 : table.size() << step);
    for (auto& slot : table) {
        if (!slot.value) continue;
        auto index = locate(next, next_shift, slot.key);
        next[index] = std::move(slot);
    }
    table.swap(next);
    shift = next_shift;
}

void List::grow() {
    constexpr auto limit = std::numeric_limits<std::ptrdiff_t>::max() / sizeof(*data);
    if (capacity > limit / 2) throw std::length_error("list is full");
    auto next = capacity ? 2 * capacity : 16;
    auto* storage = std::realloc(data, next * sizeof(*data));
    if (!storage) throw std::bad_alloc();
    data = static_cast<Int::Handle*>(storage);
    capacity = next;
}

List::~List() {
    while (count) Int::take(data[--count]);
    std::free(data);
}

std::vector<pycpp::Int> List::values() const {
    std::vector<pycpp::Int> result;
    result.reserve(count);
    for (std::size_t i = 0; i < count; ++i)
        result.push_back(Int::borrow(data[i]));
    return result;
}

std::vector<std::int64_t> Dict::keys() const {
    std::vector<std::int64_t> result;
    result.reserve(used);
    for (const auto& slot : table)
        if (slot.value) result.push_back(slot.key);
    return result;
}
