/* 122: skip the one pump that runs at every restart when the mat is already firm.
 *
 * Stock runs its microphone self test (0x9380) from the acquisition task (call at 0x7D32) after every restart
 * that asks for it: it runs the air pump for about 3 s as a noise source, whatever the pressure is, so each
 * restart adds about 10 mmHg. This replaces that one call. build.py links it behind the 121 code in console_d,
 * so nothing of 121 moves. Skipping leaves what a passed test leaves: motor off, microphone closed, the stored
 * result (DB item 0x144) and its retry counter (0x1FFF0D68) as they were. Any doubt runs the stock test. */
#include <stdint.h>

#define CALL_SELFTEST ((void (*)(void))0x9381u)
#define SELFTEST_PENDING ((int (*)(void))0x952Du) /* stored result missing, failed or not yet confirmed */
#define CAL_PRESENT ((int (*)(void))0x9DA1u)      /* pressure calibration loaded */
#define DB_READ ((int (*)(uint32_t, void *, uint32_t *))0x5308Fu)
#define ADC_REQUEST ((int (*)(const void *))0xED05u)
#define ADC_RELEASE ((void (*)(const void *))0xE81Du)
#define ADC_READ ((int (*)(uint16_t *, uint16_t *))0x9C7Du) /* one averaged conversion, pressure first */
#define TO_MMHG100 ((int32_t (*)(uint32_t))0x9C39u)        /* raw reading to mmHg x 100, by the calibration */
#define ADC_PRESSURE ((const void *)0x5CB64u)

#define DB_FIRST_PUMP_DONE 0xE7u /* stock adds it once its first pump-up after setup has finished */
#define FIRM_MMHG100 3000        /* stock tops an empty mat up only below 30.00 mmHg (0x9A3C) */
#define MAX_MMHG100 20000        /* above 200.00 mmHg, or this raw reading, stock deflates (0x987A): */
#define MAX_RAW 58000u           /* not a believable firmness */

__attribute__((section(".text.boot"), used)) void yow_boot_selftest(void) {
    if (CAL_PRESENT() && !SELFTEST_PENDING() && DB_READ(DB_FIRST_PUMP_DONE, 0, 0) == 0
        && ADC_REQUEST(ADC_PRESSURE) == 0) {
        uint16_t raw = 0u;
        (void)ADC_READ(&raw, 0); /* valve and motor are untouched: both are off since the reset */
        ADC_RELEASE(ADC_PRESSURE);
        const int32_t mmhg = TO_MMHG100(raw);
        if (raw <= MAX_RAW && mmhg >= FIRM_MMHG100 && mmhg <= MAX_MMHG100) {
            return;
        }
    }
    CALL_SELFTEST();
}
