/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * scripts/ci/uinput-probe.c — Agent B (input toolchain) diagnostic probe.
 *
 * Purpose: attribute a failing synthetic-input path to a layer. ydotool's
 * chain is client -> unix socket -> ydotoold -> /dev/uinput -> kernel evdev
 * -> libinput -> compositor. This probe bypasses the first three links and
 * tests the last three with a fresh, correctly-configured uinput device:
 *
 *   - if the cursor moves while the probe device is alive, the kernel,
 *     libinput and compositor all accept NEW uinput devices, so a ydotool
 *     failure must sit in the client/socket/daemon layers;
 *   - if the cursor does not move, the failure is at the compositor level
 *     (e.g. a Hyprland `device { enabled = false }` guard) or libinput
 *     removal — check `hyprctl devices` and the Hyprland log for
 *     "device removed" lines for the probe name.
 *
 * The device is created, emits one relative move, stays alive for
 * `hold_ms`, then destroys itself. Non-root: needs /dev/uinput write
 * access (input group or udev uaccess tag).
 *
 * Usage: uinput-probe [dx] [dy] [hold_ms]   (defaults 6 3 1500)
 */

#include <errno.h>
#include <fcntl.h>
#include <linux/uinput.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#define PROBE_DEVICE_NAME "mrl-input-probe"

int main(int argc, char **argv) {
    int dx = argc > 1 ? atoi(argv[1]) : 6;
    int dy = argc > 2 ? atoi(argv[2]) : 3;
    int hold_ms = argc > 3 ? atoi(argv[3]) : 1500;

    int fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) {
        fprintf(stderr, "PROBE open /dev/uinput: %s\n", strerror(errno));
        return 2;
    }
    ioctl(fd, UI_SET_EVBIT, EV_KEY);
    ioctl(fd, UI_SET_EVBIT, EV_REL);
    ioctl(fd, UI_SET_RELBIT, REL_X);
    ioctl(fd, UI_SET_RELBIT, REL_Y);
    ioctl(fd, UI_SET_KEYBIT, BTN_LEFT);

    struct uinput_setup us;
    memset(&us, 0, sizeof(us));
    strcpy(us.name, PROBE_DEVICE_NAME);
    us.id.bustype = BUS_USB;
    us.id.vendor = 0x1234;
    us.id.product = 0x5678;
    if (ioctl(fd, UI_DEV_SETUP, &us) < 0) {
        perror("UI_DEV_SETUP");
        return 2;
    }
    if (ioctl(fd, UI_DEV_CREATE) < 0) {
        perror("UI_DEV_CREATE");
        return 2;
    }
    fprintf(stderr, "PROBE device created name=%s\n", PROBE_DEVICE_NAME);
    usleep(200000); /* let udev + libinput register the node */

    struct input_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.type = EV_REL; ev.code = REL_X; ev.value = dx;
    ssize_t w1 = write(fd, &ev, sizeof(ev));
    memset(&ev, 0, sizeof(ev));
    ev.type = EV_REL; ev.code = REL_Y; ev.value = dy;
    ssize_t w2 = write(fd, &ev, sizeof(ev));
    memset(&ev, 0, sizeof(ev));
    ev.type = EV_SYN; ev.code = SYN_REPORT; ev.value = 0;
    ssize_t w3 = write(fd, &ev, sizeof(ev));
    fprintf(stderr, "PROBE rel(%d,%d) writes=%zd %zd %zd\n", dx, dy, w1, w2, w3);

    for (int i = 0; i < hold_ms; i += 100) usleep(100000);

    ioctl(fd, UI_DEV_DESTROY);
    close(fd);
    fprintf(stderr, "PROBE device destroyed\n");
    return 0;
}
