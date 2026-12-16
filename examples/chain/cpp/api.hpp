#pragma once
#include <vector>
#include <string>
#include <cstdint>
#include <cstddef>

double blend(double a, double b, double t = 0.5);

// Node IDs stay stable across deletions.
class Chain {
public:
    std::uint32_t append(std::uint32_t value);
    std::uint32_t get(std::uint32_t id) const;
    std::uint32_t pop(std::uint32_t id);
    std::uint32_t prev(std::uint32_t id) const;
    std::uint32_t next(std::uint32_t id) const;
    std::size_t size() const;
    std::string str() const;
    std::vector<std::uint32_t> values() const;
private:
    using ID = std::uint32_t;
    static constexpr ID end = UINT32_MAX;
    struct Node { ID value, prev, next; bool live; };
    std::vector<Node> nodes;
    ID head=end, tail=end;
    std::size_t count=0;
    const Node& find(ID id) const;
};
