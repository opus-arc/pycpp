#pragma once
#include "tools/pycpp.hpp"
#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <utility>
#include <vector>

// Integer references keep Python object identity without boxing each result.
class List {
    using Int = pycpp::Int;
    Int::Handle* data = nullptr;
    std::size_t count = 0, capacity = 0;
    void grow();
    List(const List&) = delete;
    List& operator=(const List&) = delete;

    std::size_t checked(std::ptrdiff_t index) const {
        auto pos = static_cast<std::size_t>(index);
        if (pos < count) return pos;
        if (index < 0) {
            pos = static_cast<std::size_t>(index + static_cast<std::ptrdiff_t>(count));
            if (pos < count) return pos;
        }
        throw std::out_of_range("list index out of range");
    }

public:
    List() = default;
    ~List();
    std::vector<pycpp::Int> values() const;
    std::size_t size() const noexcept { return count; }

    void append(pycpp::Int value) {
        if (count == capacity) grow();
        data[count++] = value.release();
    }

    pycpp::Int pop() {
        if (!count) throw std::out_of_range("pop from empty list");
        return Int::take(data[--count]);
    }

    pycpp::Int operator[](std::ptrdiff_t index) const { return Int::borrow(data[checked(index)]); }

    void set(std::ptrdiff_t index, pycpp::Int value) {
        auto pos = checked(index);
        Int::take(std::exchange(data[pos], value.release()));
    }
};

// Open addressing with linear probing. An empty reference marks a free slot,
// so every signed 64-bit key is legal, including both endpoints.
class Dict {
    struct Slot {
        std::int64_t key = 0;
        pycpp::Int value;
    };
    std::vector<Slot> table;
    std::size_t used = 0;
    unsigned shift = 64;

    static std::size_t locate(const std::vector<Slot>& slots, unsigned bits,
                              std::int64_t key) noexcept {
        auto x = static_cast<std::uint64_t>(key);
        // Fibonacci hashing uses the high bits of the product.
        x ^= x >> 33;
        auto pos = static_cast<std::size_t>((x * 0x9e3779b97f4a7c15ULL) >> bits);
        while (slots[pos].value && slots[pos].key != key)
            pos = (pos + 1) & (slots.size() - 1);
        return pos;
    }

    void grow();

public:
    std::size_t size() const noexcept { return used; }
    std::vector<std::int64_t> keys() const;

    pycpp::Int operator[](std::int64_t key) const {
        if (table.empty()) throw pycpp::KeyError();
        const auto& slot = table[locate(table, shift, key)];
        if (!slot.value) throw pycpp::KeyError();
        return slot.value;
    }

    void set(std::int64_t key, pycpp::Int value) {
        if (table.empty()) grow();
        auto pos = locate(table, shift, key);
        if (!table[pos].value) {
            if (used >= table.size() - table.size()/4) {
                grow();
                pos = locate(table, shift, key);
            }
            table[pos].key = key;
            ++used;
        }
        table[pos].value = std::move(value);
    }
};
