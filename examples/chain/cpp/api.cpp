#include "api.hpp"
#include <stdexcept>
double blend(double a,double b,double t) {return a+(b-a)*t;}
const Chain::Node& Chain::find(ID id) const {
    if(id>=nodes.size() || !nodes[id].live) throw std::out_of_range("unknown or deleted node");
    return nodes[id];
}
std::uint32_t Chain::append(ID value) {
    if(nodes.size()>=end) throw std::overflow_error("ID space exhausted");
    ID id=static_cast<ID>(nodes.size());
    nodes.push_back({value,tail,end,true});
    if(tail!=end) nodes[tail].next=id;
    else head=id;
    tail=id;
    ++count;
    return id;
}
std::uint32_t Chain::pop(ID id) {
    auto [v,l,r,live]=find(id);
    if(l==end) head=r; else nodes[l].next=r;
    if(r==end) tail=l; else nodes[r].prev=l;
    nodes[id].live=false;
    --count;
    return v;
}
std::uint32_t Chain::get(ID id) const {return find(id).value;}
std::uint32_t Chain::prev(ID id) const {
    auto v=find(id).prev;
    if(v==end) throw std::out_of_range("no previous node");
    return v;
}
std::uint32_t Chain::next(ID id) const {
    auto v=find(id).next;
    if(v==end) throw std::out_of_range("no next node");
    return v;
}
std::size_t Chain::size() const {return count;}
std::string Chain::str() const {return "Chain(size="+std::to_string(count)+")";}
std::vector<std::uint32_t> Chain::values() const {
    std::vector<ID> out;
    out.reserve(count);
    for(auto i=head;i!=end;i=nodes[i].next) out.push_back(nodes[i].value);
    return out;
}
