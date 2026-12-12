// SPDX-FileCopyrightText: Copyright (c) 2025-2026 XSigma
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 OR LicenseRef-Commercial
package io.xsigma.bind;

import java.lang.foreign.MemorySegment;

/** Owns one {@code xsigma_object*}. Used by generated code only. */
public final class Handle implements Runnable {
    final Library library;
    /** The Java side of an object implemented in Java, else null. */
    final Callback callback;
    private MemorySegment address;

    Handle(Library library, MemorySegment address, Callback callback) {
        this.library = library;
        this.address = address;
        this.callback = callback;
    }

    synchronized MemorySegment address() {
        if (address == null) {
            throw new IllegalStateException("the native object has been closed");
        }
        return address;
    }

    /** Releases the native object; does nothing the second time. */
    @Override
    public void run() {
        MemorySegment old;
        synchronized (this) {
            old = address;
            address = null;
        }
        if (old != null) {
            library.release(old);
            if (callback != null) {
                callback.ownerClosed();
            }
        }
    }
}
