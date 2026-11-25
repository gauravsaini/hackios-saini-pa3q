#ifndef RMX1931_BATTERY_H
#define RMX1931_BATTERY_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

struct rmx1931_battery_state {
	bool valid;
	bool present;
	bool external_connected;
	bool charge_capable;
	bool charging;
	bool full;
	unsigned soc;             /* 0..100 % */
	unsigned voltage_mv;      /* single-cell normalized mV for IOPMPowerSource */
	unsigned pack_voltage_mv; /* raw gauge mV (2S ~7400..8800 mV on RMX1931) */
	int current_ma;           /* signed mA (+charging, -discharging) */
	unsigned rem_mah;         /* remaining capacity (4000 mAh eq.) */
	unsigned fcc_mah;         /* full charge capacity (4000 mAh eq.) */
	unsigned design_mah;      /* design capacity (4000 mAh) */
	int temp_deci_c;          /* tenths of deg C (e.g. 285 = 28.5 C) */
	unsigned cycle_count;
};

void rmx1931_battery_init(void);
bool rmx1931_battery_temperature(int *deci_c);
void SweetBatteryReport(const struct rmx1931_battery_state *state);

#ifdef __cplusplus
}
#endif

#endif /* RMX1931_BATTERY_H */
