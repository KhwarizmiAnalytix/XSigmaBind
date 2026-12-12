// SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial
package io.xsigma.bind;

/** A three-element C++ {@code std::tuple}. */
public record Tuple3<A, B, C>(A first, B second, C third) {}
