#pragma once

#include "dep.h"

#if defined(__XSIGMA_WRAP__) && defined(__clang__)
#define HDR_EXPOSE __attribute__((annotate("xsigma:expose")))
#else
#define HDR_EXPOSE
#endif

namespace hdr
{
/// Header-only class whose include path comes from the INTERFACE target.
class HDR_EXPOSE thing
{
public:
    int answer() const { return dep_answer(); }
    /// Differs per configuration, to tell the built modules apart.
    bool debug() const
    {
#ifdef NDEBUG
        return false;
#else
        return true;
#endif
    }
};
}  // namespace hdr
