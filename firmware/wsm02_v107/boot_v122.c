/* 122: stop running the air pump at every restart of a mat that is set up.
 *
 * Stock runs its microphone self test (0x9380) from the acquisition task (call at 0x7D32) after every restart
 * that asks for it: it runs the air pump for about 3 s as a noise source, whatever the pressure is, so each
 * restart adds about 10 mmHg. This replaces that one call. build.py links it behind the 121 code in console_d,
 * so nothing of 121 moves.
 *
 * Skipped when the stored result is settled and the first pump-up after setup has finished. Any doubt runs the
 * stock test. The hook touches no peripheral and allocates nothing: it reads one counter in RAM and looks up one
 * database item, the same lookup stock makes from this task in its pressure state machine (0x975E). */
#include <stdint.h>

#define CALL_SELFTEST ((void (*)(void))0x9381u)
#define SELFTEST_PENDING ((int (*)(void))0x952Du) /* retries left, or no stored result; counter loaded at 0x77AA */
#define DB_READ ((int (*)(uint32_t, void *, uint32_t))0x5308Fu)

#define DB_FIRST_PUMP_DONE 0xE7u /* stock adds it once its first pump-up after setup has finished */

__attribute__((section(".text.boot"), used)) void yow_boot_selftest(void) {
    if (!SELFTEST_PENDING() && DB_READ(DB_FIRST_PUMP_DONE, 0, 0u) == 0) {
        return;
    }
    CALL_SELFTEST();
}
