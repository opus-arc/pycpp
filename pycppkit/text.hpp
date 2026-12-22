// The supported Darwin targets use little-endian UTF-16 and UTF-32 code units.
#include <cstring>
#include <filesystem>

namespace pycpp_detail {
template<class String> struct Unicode {
    using Char = typename String::value_type;
    static String read(PyObject* obj) {
        if (!PyUnicode_Check(obj)) type_error("expected str");
        const char* encoding = sizeof(Char) == 1 ? "utf-8" :
                               sizeof(Char) == 2 ? "utf-16-le" : "utf-32-le";
        Owned bytes(PyUnicode_AsEncodedString(obj, encoding, "strict"));
        size_t n = PyBytes_GET_SIZE(bytes.p);
        String out(n / sizeof(Char), Char{});
        if (n) std::memcpy(out.data(), PyBytes_AS_STRING(bytes.p), n);
        return out;
    }
    static PyObject* write(const String& value) {
        const char* data = reinterpret_cast<const char*>(value.data());
        Py_ssize_t n = length(value.size() * sizeof(Char));
        int order = -1;  // An initial U+FEFF is text, not a byte order marker.
        if constexpr (sizeof(Char) == 2) return PyUnicode_DecodeUTF16(data, n, "strict", &order);
        if constexpr (sizeof(Char) == 4) return PyUnicode_DecodeUTF32(data, n, "strict", &order);
        return PyUnicode_DecodeUTF8(data, n, "strict");
    }
};
template<> struct Container<std::wstring> : Unicode<std::wstring> {};
template<> struct Container<std::u16string> : Unicode<std::u16string> {};
template<> struct Container<std::u32string> : Unicode<std::u32string> {};
#ifdef __cpp_char8_t
template<> struct Container<std::u8string> : Unicode<std::u8string> {};
#endif

template<> struct Container<std::filesystem::path> {
    static std::filesystem::path read(PyObject* obj) {
        Owned path(PyOS_FSPath(obj));
        Owned bytes(PyUnicode_Check(path.p) ? PyUnicode_EncodeFSDefault(path.p) : path.release());
        auto n = PyBytes_GET_SIZE(bytes.p);
        auto* data = PyBytes_AS_STRING(bytes.p);
        if (std::memchr(data, 0, n)) throw std::invalid_argument("embedded null in path");
        return std::filesystem::path(data, data+n);
    }
    static PyObject* write(const std::filesystem::path& path) {
        return PyUnicode_DecodeFSDefaultAndSize(path.c_str(), length(path.native().size()));
    }
};
} // namespace pycpp_detail
