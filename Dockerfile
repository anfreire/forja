# The core, self-contained: forja plus every binary it shells out to.
#
#   docker build -t forja .
#   docker run -i --rm forja < photo.jpg > smaller.jpg
#
# Every version here is pinned to what the corpus was measured with — the
# archive's numbers were produced by exactly these encoders, so a drifting
# version is a silently different tool. mozjpeg is pinned to a commit because
# its master reports 5.0.0 without a tag; the binaries take the `moz` prefix
# the core invokes, since stock libjpeg's cjpeg answers to the same name and
# encodes nothing like it.

ARG LIBWEBP=v1.6.0
ARG AOM=v3.13.3
ARG DAV1D=1.5.3
ARG LIBYUV=6067afde563c3946eebd94f146b3824ab7a97a9c
ARG LIBAVIF=v1.3.0
ARG LIBJXL=v0.11.2
ARG JPEGLI=031a0077f5799a6041004267fc12b956c1f52a20
ARG MOZJPEG=08265790774cd0714832c9e675522acbe5581437
ARG OXIPNG=10.1.1
ARG PNGQUANT=2.18.0
ARG IMAGEQUANT_SYS=4.1.0
ARG IMAGEQUANT=4.4.1
ARG IMAGEMAGICK=7.1.2-27
ARG ECT=ab3f68bf4f0b1fdfb1646c6c70aa54a59d2515bb

# oxipng and pngquant, from their own toolchain. pngquant is the C frontend
# over the Rust imagequant engine, and the engine decides every palette, so
# it is pinned apart from the shim that wraps it: the corpus was measured
# with engine 4.4.1 under the 4.1.0 C shim, and the engine the shim resolves
# on its own quantises visibly elsewhere.
FROM rust:1-slim AS rust
ARG OXIPNG
ARG PNGQUANT
ARG IMAGEQUANT_SYS
ARG IMAGEQUANT
RUN apt-get update && apt-get install -y --no-install-recommends \
        git curl ca-certificates make pkg-config libpng-dev zlib1g-dev \
        liblcms2-dev \
    && rm -rf /var/lib/apt/lists/*
RUN cargo install --locked oxipng --version $OXIPNG --root /out
# The archive is staged only after configure has run: configure's compile
# probes feed every LDFLAGS token to gcc as C source, and a 23MB static
# archive read as C is minutes of diagnostics — a path to a file that does
# not exist yet is skipped in an instant, and only make needs the file real.
RUN mkdir /liq \
    && curl -fsSL https://static.crates.io/crates/imagequant-sys/imagequant-sys-$IMAGEQUANT_SYS.crate \
        | tar xz -C /liq --strip-components=1 \
    && cargo generate-lockfile --manifest-path /liq/Cargo.toml \
    && cargo update --manifest-path /liq/Cargo.toml \
        -p imagequant --precise $IMAGEQUANT \
    && cargo build --release --manifest-path /liq/Cargo.toml \
    && cp /liq/libimagequant.h /liq/target/release/ \
    && git clone --depth 1 -b $PNGQUANT https://github.com/kornelski/pngquant /s \
    && cd /s \
    && ./configure --with-openmp --with-libimagequant=/liq/target/release \
    && cp /liq/target/release/libimagequant_sys.a \
        /liq/target/release/libimagequant.a \
    && make STATICLIBDEPS= \
    && install /s/pngquant /out/bin \
    && rm -rf /s /liq

FROM debian:trixie-slim AS build
ARG LIBWEBP
ARG AOM
ARG DAV1D
ARG LIBYUV
ARG LIBAVIF
ARG LIBJXL
ARG JPEGLI
ARG MOZJPEG
ARG IMAGEMAGICK
ARG ECT

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential clang cmake ninja-build meson nasm perl git \
        ca-certificates pkg-config libpng-dev libjpeg62-turbo-dev \
        liblcms2-dev libgif-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
ENV PKG_CONFIG_PATH=/usr/local/lib/pkgconfig

# cwebp / dwebp — and the libwebp ImageMagick's WebP delegate links against.
RUN git clone --depth 1 -b $LIBWEBP https://github.com/webmproject/libwebp /s \
    && cmake -S /s -B /s/b -G Ninja -DBUILD_SHARED_LIBS=ON \
        -DWEBP_BUILD_CWEBP=ON -DWEBP_BUILD_DWEBP=ON -DWEBP_BUILD_VWEBP=OFF \
        -DWEBP_BUILD_GIF2WEBP=OFF -DWEBP_BUILD_IMG2WEBP=OFF \
        -DWEBP_BUILD_WEBPINFO=OFF -DWEBP_BUILD_WEBPMUX=OFF \
        -DWEBP_BUILD_ANIM_UTILS=OFF -DWEBP_BUILD_EXTRAS=OFF \
    && ninja -C /s/b install && rm -rf /s

# avifenc / avifdec: aom encodes, dav1d decodes.
RUN git clone --depth 1 -b $AOM https://aomedia.googlesource.com/aom /s \
    && cmake -S /s -B /s/b -G Ninja -DBUILD_SHARED_LIBS=ON -DENABLE_TESTS=0 \
        -DENABLE_EXAMPLES=0 -DENABLE_DOCS=0 -DENABLE_TOOLS=0 \
    && ninja -C /s/b install && rm -rf /s
RUN git clone --depth 1 -b $DAV1D https://code.videolan.org/videolan/dav1d /s \
    && meson setup /s/b /s -Denable_tools=false -Denable_tests=false \
    && ninja -C /s/b install && rm -rf /s
# libyuv is pinned to the revision the corpus's avifenc converted RGB
# through: its RGB-to-YUV rounding moves between revisions, and moved bits.
RUN git init /s && git -C /s fetch --depth 1 \
        https://chromium.googlesource.com/libyuv/libyuv $LIBYUV \
    && git -C /s checkout FETCH_HEAD \
    && cmake -S /s -B /s/b -G Ninja -DCMAKE_BUILD_TYPE=Release \
    && ninja -C /s/b install && rm -rf /s
RUN git clone --depth 1 -b $LIBAVIF https://github.com/AOMediaCodec/libavif /s \
    && cmake -S /s -B /s/b -G Ninja -DAVIF_CODEC_AOM=SYSTEM \
        -DAVIF_CODEC_DAV1D=SYSTEM -DAVIF_LIBYUV=SYSTEM -DAVIF_BUILD_APPS=ON \
    && ninja -C /s/b install && rm -rf /s

# The judge: ssimulacra2, with butteraugli for the second opinion.
RUN git clone --depth 1 --recurse-submodules --shallow-submodules \
        -b $LIBJXL https://github.com/libjxl/libjxl /s \
    && cmake -S /s -B /s/b -G Ninja -DBUILD_SHARED_LIBS=OFF \
        -DBUILD_TESTING=OFF -DJPEGXL_ENABLE_DEVTOOLS=ON \
        -DJPEGXL_ENABLE_BENCHMARK=OFF -DJPEGXL_ENABLE_EXAMPLES=OFF \
        -DJPEGXL_ENABLE_MANPAGES=OFF -DJPEGXL_ENABLE_JNI=OFF \
    && cmake --build /s/b --target ssimulacra2 butteraugli_main \
    && install /s/b/tools/ssimulacra2 /s/b/tools/butteraugli_main \
        /usr/local/bin \
    && rm -rf /s

# cjpegli, from the standalone repo the encoder graduated to — not the copy
# still riding inside libjxl under the same version number. They are not the
# same encoder: on grayscale input the bundled copy answers -q 87 with
# quantisation nearly twice as coarse, 8 dB apart on the corpus's dark
# monochrome image, and the archive's jpeg/*/grey bytes reproduce against
# this build alone.
RUN git init /s && git -C /s fetch --depth 1 \
        https://github.com/google/jpegli $JPEGLI \
    && git -C /s checkout FETCH_HEAD \
    && git -C /s submodule update --init --recursive --depth 1 \
    && cmake -S /s -B /s/b -G Ninja -DBUILD_SHARED_LIBS=OFF \
        -DBUILD_TESTING=OFF -DJPEGXL_ENABLE_BENCHMARK=OFF \
        -DJPEGXL_ENABLE_EXAMPLES=OFF -DJPEGXL_ENABLE_MANPAGES=OFF \
        -DJPEGXL_ENABLE_JNI=OFF \
    && cmake --build /s/b --target cjpegli \
    && install /s/b/tools/cjpegli /usr/local/bin \
    && rm -rf /s

# mozcjpeg / mozjpegtran.
RUN git init /s && git -C /s fetch --depth 1 \
        https://github.com/mozilla/mozjpeg $MOZJPEG \
    && git -C /s checkout FETCH_HEAD \
    && cmake -S /s -B /s/b -G Ninja -DPNG_SUPPORTED=OFF -DWITH_TURBOJPEG=OFF \
        -DBUILD_SHARED_LIBS=OFF \
    && cmake --build /s/b --target cjpeg-static jpegtran-static \
    && install /s/b/cjpeg-static /usr/local/bin/mozcjpeg \
    && install /s/b/jpegtran-static /usr/local/bin/mozjpegtran \
    && rm -rf /s

# ect — the deep PNG repack the winner gets once (palette-order x filter x
# zopfli, searched jointly). Built with clang, deliberately: GCC 16 miscompiles
# it into erratic segfaults (observed at -3 and -9 while -1 and -5 ran), and
# the corpus numbers were produced by the clang build.
RUN git init /s && git -C /s fetch --depth 1 \
        https://github.com/fhanau/Efficient-Compression-Tool $ECT \
    && git -C /s checkout FETCH_HEAD \
    && git -C /s submodule update --init --depth 1 \
    && cmake -S /s/src -B /s/b -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ \
    && cmake --build /s/b -j"$(nproc)" \
    && install /s/b/ect /usr/local/bin \
    && rm -rf /s
# Make, not Ninja, deliberately: ECT vendors mozjpeg as a CMake
# ExternalProject with undeclared byproducts, which Ninja rejects
# ("no known rule to make libjpeg.a") and Make builds fine.

# magick, Q16-HDRI — the depth and dynamic range the CICP pipeline was
# verified on — with exactly the delegates the core renders through.
RUN git clone --depth 1 -b $IMAGEMAGICK \
        https://github.com/ImageMagick/ImageMagick /s \
    && cd /s && ./configure --with-quantum-depth=16 --enable-hdri \
        --with-png --with-jpeg --with-webp --with-lcms --with-zlib \
        --without-x --without-fontconfig --without-freetype --without-pango \
        --without-heic --without-raw --without-tiff --without-openexr \
        --without-magick-plus-plus --without-perl --disable-docs \
    && make -j"$(nproc)" && make install && rm -rf /s


FROM debian:trixie-slim

# colord-data is load-bearing: the sRGB profile every colour-managed
# comparison renders through lives at its packaged path.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv libpng-dev libjpeg62-turbo-dev liblcms2-dev \
        libgif-dev zlib1g-dev libgomp1 colord-data \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /usr/local /usr/local
COPY --from=rust /out/bin /usr/local/bin
RUN ldconfig

COPY pyproject.toml /forja/
COPY src /forja/src
RUN python3 -m venv /opt/forja \
    && /opt/forja/bin/pip install --no-cache-dir /forja && rm -rf /forja
ENV PATH=/opt/forja/bin:$PATH

ENTRYPOINT ["forja"]
