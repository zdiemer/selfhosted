# Headless Blender for agent-driven jobs (see ../README.md).
#
# The official Linux tarball, not Debian's package: Debian trails upstream by
# a major version, and the tarball bundles its own Python (with numpy), OIDN,
# Embree and OpenVDB, so the only system libraries it needs are the X/GL client
# libs it links against even in background mode.
#
# Xvfb + Mesa are here for EEVEE and Workbench. Cycles on the CPU needs no
# display at all, but EEVEE always wants a GL context, and on a node with no GPU
# the only one available is Mesa's llvmpipe behind a virtual X server.
# blender-job starts Xvfb only when the job asks for it.
FROM debian:13-slim

ARG BLENDER_VERSION=5.2.6
ARG BLENDER_SHA256=cb46b4a3f2cb033e4a1813d024ca5b184bd8738194e5aca8e6d313cd8a4cde4e

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl xz-utils tar \
      libgl1 libegl1 libglx-mesa0 libgl1-mesa-dri libegl-mesa0 libvulkan1 \
      libx11-6 libxi6 libxxf86vm1 libxfixes3 libxrender1 libxext6 libxkbcommon0 \
      libsm6 libice6 libwayland-client0 libwayland-cursor0 libwayland-egl1 \
      libdecor-0-0 libgomp1 \
      xvfb xauth \
 && curl -fsSL -o /tmp/blender.tar.xz \
      "https://download.blender.org/release/Blender${BLENDER_VERSION%.*}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
 && echo "${BLENDER_SHA256}  /tmp/blender.tar.xz" | sha256sum -c - \
 && mkdir -p /opt/blender \
 && tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 \
 && rm /tmp/blender.tar.xz \
 && ln -s /opt/blender/blender /usr/local/bin/blender \
 && apt-get purge -y curl xz-utils && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

COPY --chmod=0755 blender-job /usr/local/bin/blender-job

# uid 1000 matches the claude-workspace user, so files written to the shared
# volume are owned by the same uid on both sides. HOME is on the /tmp emptyDir
# because the root filesystem is read-only in the pod.
RUN useradd -u 1000 -m -d /home/blender blender
USER 1000
ENV HOME=/tmp \
    BLENDER_USER_CONFIG=/tmp/blender/config \
    BLENDER_USER_SCRIPTS=/tmp/blender/scripts \
    BLENDER_VERSION=${BLENDER_VERSION}
WORKDIR /job
ENTRYPOINT ["/usr/local/bin/blender-job"]
