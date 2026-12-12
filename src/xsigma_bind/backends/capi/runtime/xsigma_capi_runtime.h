// SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial
//
// C++ side of the generated C ABI: objects, packed buffers, errors and callbacks.
// Included by the generated source only.
#pragma once

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <functional>
#include <limits>
#include <map>
#include <memory>
#include <new>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <tuple>
#include <type_traits>
#include <typeinfo>
#include <unordered_map>
#include <utility>
#include <vector>

#include "xsigma_capi.h"

// The address of the object as each of its exposed classes. Filled in by the module that
// knows the class, so other modules can take the object as any base they know.
struct xsigma_object
{
    const char*                                         type;
    std::shared_ptr<void>                               owner;
    std::vector<std::pair<const char*, void*>>          views;
    // Set when the object is implemented by a callback. Kept here, not found with a cast,
    // because another module may not recognise this module's generated classes.
    bool                                                is_script = false;
    xsigma_callback                                     script{};
};

#if defined(_WIN32)
#define XSIGMA_CAPI_VISIBLE
#else
#define XSIGMA_CAPI_VISIBLE __attribute__((visibility("default")))
#endif

namespace xsigma_capi
{
//---------------------------------------------------------------------- errors
struct callback_error : std::runtime_error
{
    using std::runtime_error::runtime_error;
};

inline std::string& last_error()
{
    thread_local std::string text;
    return text;
}

inline std::atomic<bool>& shut_down()
{
    static std::atomic<bool> value{false};
    return value;
}

template <typename F>
int32_t guarded(F&& body) noexcept
{
    auto fail = [](int32_t status, const char* what)
    {
        try { last_error() = what; } catch (...) {}
        return status;
    };
    try
    {
        body();
        return XSIGMA_OK;
    }
    catch (const callback_error& e) { return fail(XSIGMA_CALLBACK_FAILED, e.what()); }
    catch (const std::out_of_range& e) { return fail(XSIGMA_OUT_OF_RANGE, e.what()); }
    catch (const std::logic_error& e) { return fail(XSIGMA_INVALID_ARGUMENT, e.what()); }
    catch (const std::exception& e) { return fail(XSIGMA_ERROR, e.what()); }
    catch (...) { return fail(XSIGMA_ERROR, "unknown C++ exception"); }
}

inline void require(bool ok, const char* what)
{
    if (!ok) { throw std::invalid_argument(what); }
}

template <typename T>
T* out(T* pointer)
{
    require(pointer != nullptr, "the result pointer is NULL");
    return pointer;
}

inline uint8_t* copy_bytes(const void* data, std::size_t size)
{
    auto* p = static_cast<uint8_t*>(std::malloc(size + 1));
    if (p == nullptr) { throw std::bad_alloc(); }
    if (size != 0) { std::memcpy(p, data, size); }
    p[size] = 0;
    return p;
}

//---------------------------------------------------------------------- scalars
template <typename T>
T narrow(int64_t value)
{
    if constexpr (std::is_unsigned_v<T>)
    {
        require(value >= 0 && static_cast<uint64_t>(value) <= std::numeric_limits<T>::max(),
            "integer argument out of range");
    }
    else
    {
        require(value >= static_cast<int64_t>(std::numeric_limits<T>::min()) &&
                    value <= static_cast<int64_t>(std::numeric_limits<T>::max()),
            "integer argument out of range");
    }
    return static_cast<T>(value);
}

template <typename T>
int64_t widen(T value)
{
    if constexpr (std::is_unsigned_v<T> && sizeof(T) == 8)
    {
        if (value > static_cast<uint64_t>(std::numeric_limits<int64_t>::max()))
        {
            throw std::runtime_error("integer result does not fit in 64 signed bits");
        }
    }
    return static_cast<int64_t>(value);
}

inline std::string text(const char* value)
{
    require(value != nullptr, "string argument is NULL");
    return value;
}

inline char* text_out(const std::string& value)
{
    return reinterpret_cast<char*>(copy_bytes(value.data(), value.size()));
}

//---------------------------------------------------------------------- objects
// Specialized by the generated source for each exposed class T:
//   static constexpr const char* name;
//   static xsigma_object* wrap(std::shared_ptr<T>);   // as its most derived known class
template <typename T>
struct object_traits;

// Base of the generated classes that forward virtual calls to a callback.
struct XSIGMA_CAPI_VISIBLE script_base
{
    xsigma_callback callback;
    uint64_t        overridden;

    script_base(const xsigma_callback* cb, uint64_t mask) : callback{}, overridden(mask)
    {
        require(cb != nullptr && cb->invoke != nullptr, "callback is NULL");
        callback = *cb;
    }
    bool overrides(int method) const { return ((overridden >> method) & 1U) != 0; }
};

// Keeps the caller's object alive while C++ holds the C++ half of it.
struct keeper
{
    std::shared_ptr<void> core;
    xsigma_callback       callback;

    keeper(std::shared_ptr<void> c, const xsigma_callback& cb) : core(std::move(c)), callback(cb)
    {
        if (callback.retain != nullptr) { callback.retain(callback.user); }
    }
    keeper(const keeper&)            = delete;
    keeper& operator=(const keeper&) = delete;
    ~keeper()
    {
        if (callback.release != nullptr && !shut_down()) { callback.release(callback.user); }
    }
};

template <typename T>
std::shared_ptr<T> peek(const xsigma_object* object)
{
    using traits = object_traits<std::remove_const_t<T>>;
    if (object == nullptr) { return nullptr; }
    for (const auto& [name, address] : object->views)
    {
        if (std::strcmp(name, traits::name) == 0)
        {
            return {object->owner, static_cast<T*>(address)};
        }
    }
    throw std::invalid_argument(
        std::string("expected ") + traits::name + ", got " + object->type);
}

template <typename T>
T& get(const xsigma_object* object)
{
    const auto p = peek<T>(object);
    require(p != nullptr, "object argument is NULL");
    return *p;  // the caller's xsigma_object keeps it alive during the call
}

// For C++ that keeps the object.
template <typename T>
std::shared_ptr<T> share(const xsigma_object* object)
{
    auto p = peek<T>(object);
    if (p == nullptr || !object->is_script) { return p; }
    return {std::make_shared<keeper>(object->owner, object->script), p.get()};
}

// The object as a D when that is its most derived class. Compares names: every module has its
// own copy of a statically linked class, so its vtable and type_info addresses differ, and
// dynamic_cast does not recognise an object made by another module.
template <typename D, typename T>
std::shared_ptr<D> exactly(const std::shared_ptr<T>& value)
{
    if (std::strcmp(typeid(*value).name(), typeid(D).name()) != 0) { return nullptr; }
    return {value, static_cast<D*>(dynamic_cast<void*>(value.get()))};
}

// For classes that are not exposed but derive from one that is.
template <typename D, typename T>
std::shared_ptr<D> derived(const std::shared_ptr<T>& value)
{
    return std::dynamic_pointer_cast<D>(value);
}

template <typename T, typename... Bases>
xsigma_object* make_object(const std::shared_ptr<T>& value)
{
    auto object   = std::make_unique<xsigma_object>();
    object->type  = object_traits<T>::name;
    object->owner = value;
    object->views = {{object_traits<T>::name, value.get()},
        {object_traits<Bases>::name, static_cast<Bases*>(value.get())}...};
    if constexpr (std::is_polymorphic_v<T>)
    {
        if (const auto* script = dynamic_cast<const script_base*>(value.get()))
        {
            object->is_script = true;
            object->script    = script->callback;
        }
    }
    return object.release();
}

template <typename T>
xsigma_object* wrap(const std::shared_ptr<T>& value)
{
    using U = std::remove_const_t<T>;
    return value == nullptr ? nullptr
                            : object_traits<U>::wrap(std::const_pointer_cast<U>(value));
}

// A result that refers into `owner` (an object whose method returned a reference).
template <typename T>
xsigma_object* wrap_inner(const xsigma_object* owner, T* value)
{
    return value == nullptr ? nullptr : wrap(std::shared_ptr<T>(owner->owner, value));
}

// A result or callback argument owned by C++ elsewhere.
template <typename T>
std::shared_ptr<T> borrow(T* value)
{
    return std::shared_ptr<T>(std::shared_ptr<void>(), value);
}

//---------------------------------------------------------------------- packing
class writer
{
public:
    template <typename T>
    void raw(T value)
    {
        const auto at = bytes_.size();
        bytes_.resize(at + sizeof(T));
        std::memcpy(bytes_.data() + at, &value, sizeof(T));
    }
    void string(std::string_view value)
    {
        raw(static_cast<int64_t>(value.size()));
        bytes_.append(value);
    }
    void object(xsigma_object* value)
    {
        objects_.emplace_back(value);
        raw(value);
    }
    // The reader now owns the packed objects.
    const std::string& hand_over()
    {
        for (auto& o : objects_) { (void)o.release(); }
        objects_.clear();
        return bytes_;
    }
    void take(uint8_t** data, int64_t* size)
    {
        *data = copy_bytes(bytes_.data(), bytes_.size());
        *size = static_cast<int64_t>(bytes_.size());
        hand_over();
    }

private:
    std::string                                 bytes_;
    std::vector<std::unique_ptr<xsigma_object>> objects_;
};

class reader
{
public:
    // owns_objects: release the packed objects once they have been read.
    reader(const uint8_t* data, int64_t size, bool owns_objects)
        : at_(data), left_(size), owns_(owns_objects)
    {
        require(size >= 0 && (data != nullptr || size == 0), "packed argument is NULL");
    }
    template <typename T>
    T raw()
    {
        T value;
        std::memcpy(&value, take(sizeof(T)), sizeof(T));
        return value;
    }
    std::string string()
    {
        const auto size = raw<int64_t>();
        return {reinterpret_cast<const char*>(take(size)), static_cast<std::size_t>(size)};
    }
    const xsigma_object* object()
    {
        auto* value = raw<xsigma_object*>();
        if (owns_) { objects_.emplace_back(value); }
        return value;
    }
    // Every element takes at least one byte, so a corrupt count cannot ask for more memory
    // than the buffer holds.
    int64_t count()
    {
        const auto n = raw<int64_t>();
        require(n >= 0 && n <= left_, "packed argument is truncated");
        return n;
    }
    void finish() const { require(left_ == 0, "packed argument has trailing bytes"); }

private:
    const uint8_t* take(int64_t size)
    {
        require(size >= 0 && size <= left_, "packed argument is truncated");
        const auto* p = at_;
        at_ += size;
        left_ -= size;
        return p;
    }
    const uint8_t*                              at_;
    int64_t                                     left_;
    bool                                        owns_;
    std::vector<std::unique_ptr<xsigma_object>> objects_;
};

// VALUE types and (through object_traits) exposed classes are added by the generated source.
template <typename T, typename = void>
struct codec;

template <>
struct codec<bool>
{
    static void write(writer& w, bool v) { w.raw(static_cast<uint8_t>(v)); }
    static bool read(reader& r) { return r.raw<uint8_t>() != 0; }
};
template <typename T>
struct codec<T, std::enable_if_t<std::is_integral_v<T> && !std::is_same_v<T, bool>>>
{
    static void write(writer& w, T v) { w.raw(widen(v)); }
    static T    read(reader& r) { return narrow<T>(r.raw<int64_t>()); }
};
template <typename T>
struct codec<T, std::enable_if_t<std::is_floating_point_v<T>>>
{
    static void write(writer& w, T v) { w.raw(static_cast<double>(v)); }
    static T    read(reader& r) { return static_cast<T>(r.raw<double>()); }
};
template <typename T>
struct codec<T, std::enable_if_t<std::is_enum_v<T>>>
{
    static void write(writer& w, T v) { w.raw(static_cast<int64_t>(v)); }
    static T    read(reader& r) { return static_cast<T>(r.raw<int64_t>()); }
};
template <>
struct codec<std::string>
{
    static void        write(writer& w, std::string_view v) { w.string(v); }
    static std::string read(reader& r) { return r.string(); }
};
template <>
struct codec<std::string_view>  // results only: a reader has nothing to view
{
    static void write(writer& w, std::string_view v) { w.string(v); }
};
template <typename T>
struct codec<std::optional<T>>
{
    static void write(writer& w, const std::optional<T>& v)
    {
        w.raw(static_cast<uint8_t>(v.has_value()));
        if (v.has_value()) { codec<T>::write(w, *v); }
    }
    static std::optional<T> read(reader& r)
    {
        if (r.raw<uint8_t>() == 0) { return std::nullopt; }
        return codec<T>::read(r);
    }
};
template <typename T>
struct codec<std::vector<T>>
{
    template <typename Range>
    static void write(writer& w, const Range& v)
    {
        w.raw(static_cast<int64_t>(v.size()));
        for (const auto& x : v) { codec<T>::write(w, x); }
    }
    static std::vector<T> read(reader& r)
    {
        const auto     n = r.count();
        std::vector<T> v;
        v.reserve(static_cast<std::size_t>(n));
        for (int64_t i = 0; i < n; ++i) { v.push_back(codec<T>::read(r)); }
        return v;
    }
};
template <typename M>
struct map_codec
{
    static void write(writer& w, const M& v)
    {
        w.raw(static_cast<int64_t>(v.size()));
        for (const auto& [key, value] : v)
        {
            codec<typename M::key_type>::write(w, key);
            codec<typename M::mapped_type>::write(w, value);
        }
    }
    static M read(reader& r)
    {
        M v;
        for (auto n = r.count(); n > 0; --n)
        {
            auto key = codec<typename M::key_type>::read(r);
            v.insert_or_assign(std::move(key), codec<typename M::mapped_type>::read(r));
        }
        return v;
    }
};
template <typename K, typename V>
struct codec<std::map<K, V>> : map_codec<std::map<K, V>>
{
};
template <typename K, typename V>
struct codec<std::unordered_map<K, V>> : map_codec<std::unordered_map<K, V>>
{
};
template <typename... Ts>
struct codec<std::tuple<Ts...>>
{
    static void write(writer& w, const std::tuple<Ts...>& v)
    {
        std::apply([&w](const Ts&... x) { (codec<Ts>::write(w, x), ...); }, v);
    }
    static std::tuple<Ts...> read(reader& r) { return std::tuple<Ts...>{codec<Ts>::read(r)...}; }
};
template <typename A, typename B>
struct codec<std::pair<A, B>>
{
    static void write(writer& w, const std::pair<A, B>& v)
    {
        codec<A>::write(w, v.first);
        codec<B>::write(w, v.second);
    }
    static std::pair<A, B> read(reader& r)
    {
        A first = codec<A>::read(r);
        return {std::move(first), codec<B>::read(r)};
    }
};
template <typename T>
struct codec<std::shared_ptr<T>>
{
    static void write(writer& w, const std::shared_ptr<T>& v) { w.object(wrap(v)); }
    static std::shared_ptr<T> read(reader& r) { return share<T>(r.object()); }
};
template <typename T, typename = void>
struct is_exposed : std::false_type
{
};
template <typename T>
struct is_exposed<T, std::void_t<decltype(object_traits<T>::name)>> : std::true_type
{
};
// An exposed class held by value.
template <typename T>
struct codec<T, std::enable_if_t<is_exposed<T>::value>>
{
    static void write(writer& w, const T& v) { w.object(wrap(std::make_shared<T>(v))); }
    static T    read(reader& r) { return get<T>(r.object()); }
};

// Packs an argument of a callback. A reference to a polymorphic or non-copyable object is
// lent, and valid only during the call; anything else is copied.
template <typename T>
void pack_argument(writer& w, const T& v)
{
    if constexpr (is_exposed<T>::value)
    {
        if constexpr (std::is_polymorphic_v<T> || !std::is_copy_constructible_v<T>)
        {
            w.object(wrap(borrow(&v)));
        }
        else
        {
            codec<T>::write(w, v);
        }
    }
    else
    {
        codec<T>::write(w, v);
    }
}

template <typename T>
T unpack(const uint8_t* data, int64_t size, bool owns_objects = false)
{
    reader r(data, size, owns_objects);
    T      value = codec<T>::read(r);
    r.finish();
    return value;
}

template <typename T, typename V>
void pack(const V& value, uint8_t** data, int64_t* size)
{
    out(data);
    out(size);
    writer w;
    codec<T>::write(w, value);
    w.take(data, size);
}

//---------------------------------------------------------------------- callbacks
template <typename R, typename... Args>
R call(const xsigma_callback& cb, int method, const Args&... args)
{
    if (shut_down()) { throw callback_error("the script runtime has shut down"); }
    writer w;
    (pack_argument(w, args), ...);
    const std::string& bytes  = w.hand_over();
    uint8_t*           data   = nullptr;
    int64_t            size   = 0;
    const int32_t      status = cb.invoke(cb.user, method,
        reinterpret_cast<const uint8_t*>(bytes.data()), static_cast<int64_t>(bytes.size()),
        &data, &size);
    const std::unique_ptr<uint8_t, decltype(&std::free)> owned(data, &std::free);
    if (status != XSIGMA_OK)
    {
        throw callback_error(data != nullptr && size > 0
                                 ? std::string(reinterpret_cast<char*>(data),
                                       static_cast<std::size_t>(size))
                                 : "callback failed");
    }
    if constexpr (!std::is_void_v<R>)
    {
        try
        {
            return unpack<R>(data, size, true);
        }
        catch (const std::invalid_argument& e)
        {
            throw callback_error(std::string("bad callback result: ") + e.what());
        }
    }
}

// For a noexcept method: an error cannot reach the caller, so say what it was.
template <typename R, typename... Args>
R call_noexcept(const xsigma_callback& cb, int method, const Args&... args) noexcept
{
    try
    {
        return call<R>(cb, method, args...);
    }
    catch (const std::exception& e)
    {
        std::fprintf(stderr, "callback of a noexcept C++ method failed: %s\n", e.what());
        std::terminate();
    }
}

template <typename F>
struct function;

template <typename R, typename... Args>
struct function<R(Args...)>
{
    static std::function<R(Args...)> make(const xsigma_callback* cb)
    {
        if (cb == nullptr) { return {}; }
        require(cb->invoke != nullptr, "callback has no invoke function");
        auto held = std::make_shared<keeper>(nullptr, *cb);
        return [held](Args... args) -> R
        {
            return call<R>(held->callback, 0, args...);
        };
    }
};
}  // namespace xsigma_capi
