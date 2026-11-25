/*
 * Darwin-on-redwood: Apple80211, answered in the kernel.
 *
 * iOS's Wi-Fi side -- wifid, and through it Settings and the status bar -- talks to a Wi-Fi
 * driver in requests that were once ioctls and are, where the driver offers no user client,
 * ioctls still: SIOCGA80211 and SIOCSA80211 on any socket, with a struct apple80211req that
 * names the interface, a request type, a value, and a buffer in the caller's memory
 * (IO80211.framework: Apple80211Get/Set and their kin all end there). XNU hands an interface
 * ioctl it does not know to the interface, so they arrive in bsd/dev/redwood_net.c, which
 * passes them here when its link is a radio.
 *
 * What is asked is answered from the station boundary (sys/redwood_sta.h): the radio's power,
 * its channels, a scan and what it heard, the network joined. What happens there by itself is
 * told to iOS the way a driver tells it: kernel events of class 6 (IEEE 802.11), subclass 1,
 * whose code is Apple80211's own event number and whose data begins with the interface's name
 * in 16 bytes (IO80211.framework reads them from a PF_SYSTEM socket and compares the name).
 *
 * Every request is still written to the log -- who asks, get or set, the type, the value, the
 * length -- because which of them wifid needs is found that way. Never what a request carries:
 * a network's name or its key may be in there.
 *
 * The request types and the layouts are Apple's. The old ones are as the headers of its open
 * IO80211 sources once described them (apple80211_ioctl.h, apple80211_var.h); where iOS 16.5
 * differs the layout was read out of IO80211.framework of 16.5, which fills and reads the same
 * structures on the other side (Apple80211GetWithIOCTL, _getScanData, _addScanResultToList,
 * _performAssociation, _dispatchAsyncAssocEvent, _dispatchLinkChangedEvent).
 *
 * A join: ASSOCIATE (20) carries the network's name, perhaps its access point, and the
 * passphrase as typed (the framework does not make the key of it), and is answered at once;
 * when the station has joined or failed, event 9 says so, and ASSOCIATE_RESULT (21) gives the
 * outcome as one of Apple80211's result numbers, which the framework turns into its errors:
 * 1 success, 21 "invalid PMK" (a wrong passphrase), 9 a timeout, 2 anything else.
 */
#include <kern/kalloc.h>
#include <kern/locks.h>
#include <libkern/libkern.h>
#include <sys/errno.h>
#include <sys/kern_event.h>
#include <sys/kernel.h>
#include <sys/proc.h>
#include <sys/redwood_input.h>
#include <sys/redwood_net.h>
#include <sys/redwood_sta.h>
#include <sys/sockio.h>
#include <sys/systm.h>

#define SIOCSA80211             0x802869c8u     /* _IOW('i', 200, struct apple80211req) */
#define SIOCGA80211             0xc02869c9u     /* _IOWR('i', 201, struct apple80211req) */

struct apple80211req {
	char req_if_name[16];
	int32_t req_type;
	int32_t req_val;
	uint32_t req_len;
	user_addr_t req_data __attribute__((aligned(8)));
};

/* (as far as they have come by: the names help reading the log) */
static const char *
type_name(int32_t type)
{
	static const struct {
		int32_t type;
		const char *name;
	} names[] = {
		{ 1, "SSID" }, { 2, "AUTH_TYPE" }, { 3, "CIPHER_KEY" }, { 4, "CHANNEL" }, { 5, "POWERSAVE" }, { 6, "PROTMODE" },
		{ 7, "TXPOWER" }, { 8, "RATE" }, { 9, "BSSID" }, { 10, "SCAN_REQ" }, { 11, "SCAN_RESULT" }, { 12, "CARD_CAPABILITIES" },
		{ 13, "STATE" }, { 14, "PHY_MODE" }, { 15, "OP_MODE" }, { 16, "RSSI" }, { 17, "NOISE" }, { 18, "INT_MIT" }, { 19, "POWER" },
		{ 20, "ASSOCIATE" }, { 21, "ASSOCIATE_RESULT" }, { 22, "DISASSOCIATE" }, { 23, "STATUS_DEV_NAME" }, { 24, "IBSS_MODE" },
		{ 25, "HOST_AP_MODE" }, { 26, "AP_MODE" }, { 27, "SUPPORTED_CHANNELS" }, { 28, "LOCALE" }, { 29, "DEAUTH" },
		{ 30, "COUNTERMEASURES" }, { 32, "RATE_SET" }, { 42, "STATION_LIST" }, { 43, "DRIVER_VERSION" },
		{ 44, "HARDWARE_VERSION" }, { 46, "RSN_IE" }, { 47, "BACKGROUND_SCAN" }, { 48, "AP_IE_LIST" }, { 49, "STATS" },
		{ 50, "ASSOCIATION_STATUS" }, { 51, "COUNTRY_CODE" }, { 54, "RADIO_INFO" }, { 57, "MCS" }, { 66, "MCS_INDEX_SET" },
		{ 79, "STA_STATS" }, { 80, "ROAM_THRESH" }, { 85, "IE" }, { 86, "SCAN_REQ_MULTIPLE" }, { 87, "BTCOEX_MODE" },
		{ 90, "SCANCACHE_CLEAR" }, { 94, "VIRTUAL_IF_CREATE" }, { 95, "VIRTUAL_IF_DELETE" }, { 96, "VIRTUAL_IF_ROLE" },
		{ 97, "VIRTUAL_IF_PARENT" }, { 103, "CURRENT_NETWORK" }, { 106, "RSSI_BOUNDS" }, { 107, "ROAM" },
		{ 115, "POWER_DEBUG_INFO" }, { 207, "CHANNELS_INFO" }, { 254, "HW_SUPPORTED_CHANNELS" }, { 365, "SENSING_ENABLE" },
		{ 383, "SET_PROPERTY" },
		{ 473, "MIMO_CONFIG" }, { 481, "HEARTBEAT" }, { 483, "EXTERNAL_POWER_STATE" }, { 485, "APP_STATE" },
		{ 512, "INFRA_ENUMERATED" }, { 560, "PROTOCOL_CLEANUP_COMPLETE" }, { 564, "FILTER_MONITOR_EVENTS" },
		{ 582, "REAL_TIME_3PARTY_APP" },
	};

	for (unsigned i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		if (names[i].type == type) {
			return names[i].name;
		}
	}
	return "?";
}

/* ---- the layouts ------------------------------------------------------------------------------------------ */

#define CHANNEL_20MHZ           0x2u
#define CHANNEL_2GHZ            0x8u
#define CHANNEL_5GHZ            0x10u
#define CHANNEL_ACTIVE          0x80u           /* the radio may send there */
#define CHANNEL_DFS             0x100u

struct apple80211_channel {
	uint32_t version, channel, flags;
};

/* SUPPORTED_CHANNELS (27) and HW_SUPPORTED_CHANNELS (254): 4824 bytes */
struct apple80211_channels {
	uint32_t version, count;
	struct apple80211_channel channels[401];
	uint32_t unused;
};

/* CHANNELS_INFO (207): 10016 bytes; of each channel a byte in each of several rows, and a word of flags */
struct apple80211_channels_info {
	uint8_t unknown_0[12];
	uint16_t count;
	uint8_t unknown_1[800];
	uint8_t number[400], indoor[400], dfs[400], passive[400], wide_40[400], wide_80[400];
	uint8_t unknown_2[1602];
	uint32_t flags[400];
	uint8_t unknown_3[3600];
} __attribute__((packed));

#define SCAN_REQUEST_IOS16_BYTES        5456
#define SCAN_RESULT_IOS16_BYTES         1164
#define SCAN_RESULT_IOS16_ELEMENTS      1024

/* SCAN_REQ (10): 5528 bytes in iOS 26 (5456 bytes in iOS 16.5) */
struct apple80211_scan_request {
	uint32_t version, bss_type;
	uint8_t bssid[6], unused_0[2];
	uint32_t ssid_length;
	uint8_t ssid[32];
	uint32_t scan_type;                     /* 1: asking, 2: listening only, 3: fast */
	uint32_t phy_mode;
	uint16_t dwell_ms, unused_1;
	uint32_t rest_ms;
	uint32_t channel_count;
	struct apple80211_channel channels[400];
	uint64_t flags;
	uint32_t unused_2;
	uint32_t name_count;                    /* networks asked for by name, each in 56 bytes */
	uint8_t names[10][56];
	uint32_t short_ssid;
	char scan_uuid[64];
	uint8_t ios26_tail[12];
};

/* SCAN_RESULT (11) and CURRENT_NETWORK (103): 2272 bytes in iOS 26 (1164 bytes in iOS 16.5) */
struct apple80211_scan_result {
	uint32_t version;
	struct apple80211_channel channel;
	uint16_t noise_known;
	int16_t noise, snr, rssi;
	uint16_t beacon_interval, capability;
	uint8_t bssid[6];
	uint8_t rate_count, unused_0;
	uint32_t rates[15];                     /* Mbit/s */
	uint8_t ssid_length, ssid[32], unused_1[3];
	uint32_t age_ms;
	uint8_t flags, unused_2;
	uint16_t elements_length;               /* comes in as the room there is */
	uint8_t elements[2048];
	char scan_uuid[64];
	uint8_t ios26_tail[20];
};

/* ASSOCIATE (20): 908 bytes in iOS 26 (auth_lower/auth_upper widened to 32-bit, shifting what follows by +4 bytes) */
struct apple80211_assoc {
	uint32_t version;
	uint16_t mode, unused_0;
	uint32_t auth_lower, auth_upper;
	uint32_t ssid_length;
	uint8_t ssid[32];
	uint8_t bssid[6], unused_1[2];
	uint32_t key_version, key_length, key_cipher;   /* cipher 10: a passphrase as typed; 6: the key (from 64 hex digits) */
	uint16_t key_flags, key_index;
	uint8_t key[64];
	uint8_t rest[768];
};

/* ASSOCIATE (20) in iOS 16.5: 592 bytes */
struct apple80211_assoc_ios16 {
	uint32_t version;
	uint16_t mode, auth_lower, auth_upper, unused_0;
	uint32_t ssid_length;
	uint8_t ssid[32];
	uint8_t bssid[6], unused_1[2];
	uint32_t key_version, key_length, key_cipher;
	uint16_t key_flags, key_index;
	uint8_t key[64];
	uint8_t rest[0x250 - 0x88];
};

#define CIPHER_PMK              6
#define CIPHER_PASSPHRASE       10

/* the link event's data: 44 bytes in iOS 26 (IO80211 checks w2 == 44 at 0x25ca90a7c) */
struct apple80211_link_changed {
	uint8_t down;
	uint8_t involuntary;
	int8_t snr;
	int8_t noise;
	int32_t rssi;
	uint32_t reason;
	uint32_t subreason;
	uint32_t flags;
	int32_t rssi_ext;
	int8_t per_chain_rssi[8];
	int8_t per_chain_noise[8];
	int8_t bt_coex;
	uint8_t pad[3];
};

_Static_assert(sizeof(struct apple80211_assoc) == 908 && offsetof(struct apple80211_assoc, ssid_length) == 0x10 &&
    offsetof(struct apple80211_assoc, key) == 0x4c && offsetof(struct apple80211_assoc, rest) == 0x8c,
    "the association request as iOS 26 has it");
_Static_assert(sizeof(struct apple80211_assoc_ios16) == 592 && offsetof(struct apple80211_assoc_ios16, key) == 0x48,
    "the association request as iOS 16.5 has it");
_Static_assert(sizeof(struct apple80211_link_changed) == 44 &&
    offsetof(struct apple80211_link_changed, rssi) == 0x04 &&
    offsetof(struct apple80211_link_changed, reason) == 0x08 &&
    offsetof(struct apple80211_link_changed, rssi_ext) == 0x14 &&
    offsetof(struct apple80211_link_changed, bt_coex) == 0x28,
    "the link event as iOS 26 reads it");
_Static_assert(sizeof(struct apple80211_channels) == 4824, "the channel list as iOS 16.5 has it");
_Static_assert(sizeof(struct apple80211_channels_info) == 10016 && offsetof(struct apple80211_channels_info, number) == 0x32e &&
    offsetof(struct apple80211_channels_info, flags) == 0x12d0, "the channels' description as iOS 16.5 has it");
_Static_assert(sizeof(struct apple80211_scan_request) == 5528 && offsetof(struct apple80211_scan_request, channels) == 0x48 &&
    offsetof(struct apple80211_scan_request, flags) == 0x1308 && offsetof(struct apple80211_scan_request, names) == 0x1318 &&
    offsetof(struct apple80211_scan_request, short_ssid) == 0x1548 &&
    offsetof(struct apple80211_scan_request, scan_uuid) == 0x154c,
    "the scan request as iOS 26 has it");
_Static_assert(sizeof(struct apple80211_scan_result) == 2272 && offsetof(struct apple80211_scan_result, ssid_length) == 0x60 &&
    offsetof(struct apple80211_scan_result, age_ms) == 0x84 && offsetof(struct apple80211_scan_result, elements) == 0x8c &&
    offsetof(struct apple80211_scan_result, scan_uuid) == 0x88c,
    "a scan's result as iOS 26 has it");

/* Apple80211's events (APPLE80211_M_...) */
enum { EVENT_POWER_CHANGED = 1, EVENT_SSID_CHANGED = 2, EVENT_BSSID_CHANGED = 3, EVENT_LINK_CHANGED = 4, EVENT_ASSOC_DONE = 9,
       EVENT_SCAN_DONE = 10 };

static const char interface_name[16] = "en0";   /* (bsd/dev/redwood_net.c makes one interface, and that is its name) */

static LCK_GRP_DECLARE(apple80211_lock_group, "redwood-apple80211");
static LCK_MTX_DECLARE(apple80211_lock, &apple80211_lock_group);
static unsigned result_next;                    /* which of what the last scan heard a SCAN_RESULT request gets next */
static uint32_t join_result;                    /* of the last join asked for: 0 while it runs, then Apple80211's number */
static char last_scan_uuid[64];                 /* UUID of the last SCAN_REQ, for SCAN_RESULT / CURRENT_NETWORK */
static uint16_t scan_filter_freqs[64];          /* IO80211 split-scan stage channel filter */
static unsigned scan_filter_count;
static bool scan_filter_active;
static bool scan_directed;                      /* true when SCAN_REQ asked for specific SSID(s) */

/* ---- channels ---------------------------------------------------------------------------------------- */

static unsigned
channel_number(unsigned frequency)
{
	return frequency == 2484 ? 14 : frequency < 4000 ? (frequency - 2407) / 5 : (frequency - 5000) / 5;
}

static unsigned
channel_frequency(const struct apple80211_channel *channel)
{
	bool low = channel->flags & CHANNEL_2GHZ ? true : channel->flags & CHANNEL_5GHZ ? false : channel->channel <= 14;

	if (channel->channel == 0 || channel->channel > 196 || (channel->flags & 0x2000)) {     /* (0x2000: 6 GHz) */
		return 0;
	}
	return low ? (channel->channel == 14 ? 2484 : 2407 + 5 * channel->channel) : 5000 + 5 * channel->channel;
}

static void
channel_fill(struct apple80211_channel *channel, unsigned frequency, unsigned flags)
{
	channel->version = 1;
	channel->channel = channel_number(frequency);
	channel->flags = CHANNEL_20MHZ | (frequency < 4000 ? CHANNEL_2GHZ : CHANNEL_5GHZ) | (flags & REDWOOD_STA_CHANNEL_PASSIVE ?
	    0 : CHANNEL_ACTIVE) | (flags & REDWOOD_STA_CHANNEL_RADAR ? CHANNEL_DFS : 0);
}

/* ---- what the caller is given back ------------------------------------------------------------------- */

/* At most as many bytes as it has room for. */
static int
give(const struct apple80211req *request, const void *data, size_t length)
{
	return request->req_data == USER_ADDR_NULL ? 0 : copyout(data, request->req_data, length < request->req_len ? length :
	       request->req_len);
}

static bool
valid_scan_uuid(const char uuid[64])
{
	if ((uint8_t)uuid[0] <= 0x20 || (uint8_t)uuid[0] >= 0x7f) {
		return false;
	}
	for (unsigned i = 1; i < 64; i++) {
		uint8_t c = (uint8_t)uuid[i];

		if (c == 0) {
			return true;
		}
		if (c < 0x20 || c >= 0x7f) {
			return false;
		}
	}
	return false;
}

/* An access point in the form a scan's result has; the caller has said how much room for elements there is. */
static int
give_network(const struct apple80211req *request, const struct redwood_sta_bss *bss)
{
	struct apple80211_scan_result *result;
	unsigned max_room, room;
	size_t in_len;
	char uuid[64] = { 0 };
	int error;

	if (request->req_data == USER_ADDR_NULL || request->req_len < SCAN_RESULT_IOS16_BYTES) {
		return EINVAL;
	}
	result = kalloc_data(sizeof(*result), Z_WAITOK | Z_ZERO);
	if (result == NULL) {
		return ENOMEM;
	}
	max_room = request->req_len >= sizeof(*result) ? sizeof(result->elements) : SCAN_RESULT_IOS16_ELEMENTS;
	room = max_room;
	in_len = request->req_len < sizeof(*result) ? request->req_len : sizeof(*result);
	if (copyin(request->req_data, result, in_len) == 0) {
		if (result->elements_length != 0 && result->elements_length < room) {
			room = result->elements_length;
		}
		if (in_len >= offsetof(struct apple80211_scan_result, scan_uuid) + sizeof(result->scan_uuid) &&
		    valid_scan_uuid(result->scan_uuid)) {
			memcpy(uuid, result->scan_uuid, sizeof(uuid));
		}
	}
	if (uuid[0] == '\0') {
		lck_mtx_lock(&apple80211_lock);
		memcpy(uuid, last_scan_uuid, sizeof(uuid));
		lck_mtx_unlock(&apple80211_lock);
	}
	bzero(result, sizeof(*result));
	result->version = 1;
	channel_fill(&result->channel, bss->frequency, 0);
	result->noise_known = 1;
	result->noise = -95;
	result->snr = bss->rssi > -95 ? (int16_t)(bss->rssi + 95) : 0;
	result->rssi = bss->rssi;
	result->beacon_interval = bss->beacon_interval;
	result->capability = bss->capability;
	memcpy(result->bssid, bss->bssid, sizeof(result->bssid));
	result->ssid_length = bss->ssid_length;
	memcpy(result->ssid, bss->ssid, bss->ssid_length);
	result->age_ms = bss->age_ms;
	result->elements_length = (uint16_t)(bss->elements_length <= room ? bss->elements_length : 0);
	memcpy(result->elements, bss->elements, result->elements_length);
	/* the rates it says it has (elements 1 and 50: units of 500 kbit/s, the top bit marks the ones everybody must have) */
	for (unsigned at = 0; at + 2 <= bss->elements_length && at + 2 + bss->elements[at + 1] <= bss->elements_length;
	    at += 2 + bss->elements[at + 1]) {
		for (unsigned i = 0; (bss->elements[at] == 1 || bss->elements[at] == 50) && i < bss->elements[at + 1]; i++) {
			unsigned rate = (bss->elements[at + 2 + i] & 0x7f) / 2;

			if (rate != 0 && rate <= 54 && result->rate_count < 15) {
				result->rates[result->rate_count++] = rate;
			}
		}
	}
	memcpy(result->scan_uuid, uuid, sizeof(result->scan_uuid));
	error = copyout(result, request->req_data, in_len);
	kfree_data(result, sizeof(*result));
	return error;
}

/* ---- get ---------------------------------------------------------------------------------------------- */

static int
get(struct apple80211req *request)
{
	struct redwood_sta_state *state;
	int error = 0;

	switch (request->req_type) {
	case 43:
	case 44: {                              /* the driver's and the hardware's name: the text alone, in 256 bytes */
		static const char name[256] = "redwood: ath11k for the WCN6750";

		return give(request, name, sizeof(name));
	}
	case 12: {
		/*
		 * What the card can do, a bit each (apple80211_var.h: APPLE80211_CAP_*): 21 bytes in iOS 26
		 * (13 bytes in iOS 16.5), the bits alone, from the first (the framework hands in a buffer that
		 * begins after the old header's version word). AES, AES-CCM, power management, short slot and
		 * preamble, WPA2, WME, short guard interval at 20 MHz. Read wrong, the framework sees no WPA2
		 * and builds no join for a WPA2 network ("Unable to join").
		 */
		uint8_t bits[21] = { 0 };
		static const uint8_t has[] = { 2, 3, 6, 9, 10, 14, 17, 19 };

		for (unsigned i = 0; i < sizeof(has); i++) {
			bits[has[i] / 8] |= (uint8_t)(1u << (has[i] % 8));
		}
		return give(request, bits, sizeof(bits));
	}
	case 51: {                              /* the regulatory country code: 3-byte NUL-terminated ASCII */
		static const char country[3] = "IN";

		if (request->req_data == USER_ADDR_NULL || request->req_len < sizeof(country)) {
			return EINVAL;
		}
		return copyout(country, request->req_data, sizeof(country));
	}
	case 19: {                              /* the radio's power: one radio. Until the driver is up it counts as on: it */
		struct {                        /* is being brought up, and iOS asks this once, early */
			uint32_t version, radios, state[4];
		} answer = { .version = 1, .radios = 1, .state = { !redwood_sta_present() || redwood_sta_powered() } };

		return give(request, &answer, sizeof(answer));
	}
	case 15:                                /* the mode: a station (APPLE80211_M_STA) */
		request->req_val = 1;
		return 0;
	case 27:
	case 254: {                             /* the channels the radio may tune to */
		struct apple80211_channels *answer;
		struct redwood_sta_channel channels[96];
		unsigned count = redwood_sta_channels(channels, 96);

		if (count == 0 || (answer = kalloc_data(sizeof(*answer), Z_WAITOK | Z_ZERO)) == NULL) {
			return count == 0 ? ENXIO : ENOMEM;
		}
		answer->version = 1;
		answer->count = count;
		for (unsigned i = 0; i < count; i++) {
			channel_fill(&answer->channels[i], channels[i].frequency, channels[i].flags);
		}
		error = give(request, answer, sizeof(*answer));
		kfree_data(answer, sizeof(*answer));
		return error;
	}
	case 207: {                             /* ... and more of each */
		struct apple80211_channels_info *answer;
		struct redwood_sta_channel channels[96];
		unsigned count = redwood_sta_channels(channels, 96);

		if (count == 0 || (answer = kalloc_data(sizeof(*answer), Z_WAITOK | Z_ZERO)) == NULL) {
			return count == 0 ? ENXIO : ENOMEM;
		}
		answer->count = (uint16_t)count;
		for (unsigned i = 0; i < count; i++) {
			struct apple80211_channel channel;

			channel_fill(&channel, channels[i].frequency, channels[i].flags);
			answer->number[i] = (uint8_t)channel.channel;
			answer->dfs[i] = (channels[i].flags & REDWOOD_STA_CHANNEL_RADAR) != 0;
			answer->passive[i] = (channels[i].flags & REDWOOD_STA_CHANNEL_PASSIVE) != 0;
			answer->flags[i] = channel.flags;
		}
		error = give(request, answer, sizeof(*answer));
		kfree_data(answer, sizeof(*answer));
		return error;
	}
	case 21:                                /* how the last join went (0: not over yet) */
		lck_mtx_lock(&apple80211_lock);
		request->req_val = (int32_t)join_result;
		lck_mtx_unlock(&apple80211_lock);
		return 0;
	case 11: {                              /* what the last scan heard, one access point a request; EIO: that was all */
		struct redwood_sta_bss *bss = kalloc_data(sizeof(*bss), Z_WAITOK);
		uint16_t freqs[64];
		unsigned freq_count;
		bool filter, directed, there = false;

		if (bss == NULL) {
			return ENOMEM;
		}
		lck_mtx_lock(&apple80211_lock);
		filter = scan_filter_active;
		directed = scan_directed;
		freq_count = scan_filter_count;
		if (freq_count > 0) {
			memcpy(freqs, scan_filter_freqs, freq_count * sizeof(freqs[0]));
		}
		lck_mtx_unlock(&apple80211_lock);
		for (;;) {
			unsigned index;
			lck_mtx_lock(&apple80211_lock);
			index = result_next++;
			lck_mtx_unlock(&apple80211_lock);
			if (!redwood_sta_heard(index, bss)) {
				break;
			}
			if (!directed && (bss->ssid_length == 0 || bss->ssid[0] == '\0')) {
				continue;
			}
			if (filter) {
				bool match = false;
				for (unsigned j = 0; j < freq_count; j++) {
					if (freqs[j] == bss->frequency) {
						match = true;
						break;
					}
				}
				if (!match) {
					continue;
				}
			}
			there = true;
			break;
		}
		error = there ? give_network(request, bss) : EIO;
		kfree_data(bss, sizeof(*bss));
		return error;
	}
	default:
		break;
	}

	/* the rest is about the network joined, and there is none unless the station says so */
	if ((state = kalloc_data(sizeof(*state), Z_WAITOK)) == NULL) {
		return ENOMEM;
	}
	redwood_sta_state(state);
	switch (request->req_type) {
	case 13:                                /* the state: APPLE80211_S_INIT 0, _SCAN 1, _AUTH 2, _ASSOC 3, _RUN 4 */
		request->req_val = state->phase == REDWOOD_STA_JOINED ? 4 : state->phase == REDWOOD_STA_JOINING ? 2 :
		    state->phase == REDWOOD_STA_SCANNING ? 1 : 0;
		break;
	case 1:                                 /* its name; the length goes back in the request */
		if (state->phase != REDWOOD_STA_JOINED) {
			error = ENXIO;
		} else if ((error = give(request, state->bss.ssid, state->bss.ssid_length)) == 0) {
			request->req_len = state->bss.ssid_length;
		}
		break;
	case 9:                                 /* its access point's address */
		error = state->phase != REDWOOD_STA_JOINED ? ENXIO : give(request, state->bss.bssid, 6);
		break;
	case 4: {                               /* its channel */
		struct {
			uint32_t version;
			struct apple80211_channel channel;
		} answer = { .version = 1 };

		if (state->phase != REDWOOD_STA_JOINED) {
			error = ENXIO;
		} else {
			channel_fill(&answer.channel, state->bss.frequency, 0);
			error = give(request, &answer, sizeof(answer));
		}
		break;
	}
	case 16: {                              /* how strongly it is heard: dBm, per radio and all together, twice over */
		struct {
			uint32_t version, radios, unit;
			int32_t each[4], all, each_ext[4], all_ext;
		} answer = { .version = 1, .radios = 1, .each = { state->bss.rssi }, .all = state->bss.rssi,
			     .each_ext = { state->bss.rssi }, .all_ext = state->bss.rssi };

		error = state->phase != REDWOOD_STA_JOINED ? ENXIO : give(request, &answer, sizeof(answer));
		break;
	}
	case 103:                               /* all of it, as a scan's result */
		error = state->phase != REDWOOD_STA_JOINED ? ENXIO : give_network(request, &state->bss);
		break;
	case 2: {				/* how it was joined: open system, then WPA2 when Privacy cap bit set */
		struct {
			uint32_t version, lower, upper, extended;
		} answer = { .version = 1, .lower = 1, .upper = (state->bss.capability & 0x0010) ? 8 : 0 };

		error = state->phase != REDWOOD_STA_JOINED ? ENXIO : give(request, &answer, sizeof(answer));
		break;
	}
	default:
		error = EOPNOTSUPP;
		break;
	}
	kfree_data(state, sizeof(*state));
	return error;
}

/* ---- set ---------------------------------------------------------------------------------------------- */

static int
set_scan(const struct apple80211req *request, char *said, size_t said_size)
{
	struct apple80211_scan_request *asked;
	struct redwood_sta_scan *what;
	unsigned unknown = 0;
	int error;

	if (request->req_data == USER_ADDR_NULL ||
	    (request->req_len != sizeof(*asked) && request->req_len != SCAN_REQUEST_IOS16_BYTES)) {
		return EINVAL;
	}
	if (!redwood_sta_present()) {
		return EBUSY;                   /* (the radio is still being brought up: the framework tries again) */
	}
	asked = kalloc_data(sizeof(*asked), Z_WAITOK | Z_ZERO);
	what = kalloc_data(sizeof(*what), Z_WAITOK | Z_ZERO);
	if (asked == NULL || what == NULL || (error = copyin(request->req_data, asked, request->req_len)) != 0) {
		error = asked == NULL || what == NULL ? ENOMEM : error;
		goto out;
	}
	asked->scan_uuid[sizeof(asked->scan_uuid) - 1] = '\0';
	if (asked->ssid_length <= sizeof(what->ssid)) {
		what->ssid_length = (uint8_t)asked->ssid_length;
		memcpy(what->ssid, asked->ssid, asked->ssid_length);
	}
	what->passive = asked->scan_type == 2;
	what->dwell_ms = asked->dwell_ms;
	for (unsigned i = 0; i < asked->channel_count && i < 400; i++) {
		unsigned frequency = channel_frequency(&asked->channels[i]);

		if (frequency != 0) {
			if (what->frequency_count < 64) {
				what->frequencies[what->frequency_count++] = (uint16_t)frequency;
			}
		} else {
			unknown++;
		}
	}
	if (asked->channel_count != 0 && what->frequency_count == 0) {
		/*
		 * IO80211 splits full scans into per-band stages (including a 6 GHz-only
		 * stage on iOS 26) and aborts the whole scan if any stage returns EINVAL.
		 * Complete unsupported-band stages immediately with 0 matching results.
		 */
		what->skip_radio = true;
	}
	snprintf(said, said_size, " (a scan: type %u, %u channels of which %u are not the radio's%s, %u ms on each, a name of %u bytes, "
	    "%u more names, flags %#llx)", asked->scan_type, asked->channel_count, unknown,
	    what->skip_radio ? " [skip-band]" : "", asked->dwell_ms, asked->ssid_length,
	    asked->name_count, asked->flags);
	lck_mtx_lock(&apple80211_lock);
	result_next = 0;
	scan_directed = (asked->ssid_length != 0 || asked->name_count != 0);
	scan_filter_active = (asked->channel_count != 0 && what->frequency_count < 64);
	scan_filter_count = what->frequency_count;
	if (what->frequency_count > 0) {
		memcpy(scan_filter_freqs, what->frequencies, what->frequency_count * sizeof(what->frequencies[0]));
	}
	bzero(last_scan_uuid, sizeof(last_scan_uuid));
	if (valid_scan_uuid(asked->scan_uuid)) {
		memcpy(last_scan_uuid, asked->scan_uuid, sizeof(last_scan_uuid));
	}
	lck_mtx_unlock(&apple80211_lock);
	error = redwood_sta_ask_scan(what);
out:
	if (asked != NULL) {
		kfree_data(asked, sizeof(*asked));
	}
	if (what != NULL) {
		kfree_data(what, sizeof(*what));
	}
	return error;
}

static int
set_join(const struct apple80211req *request, char *said, size_t said_size)
{
	struct apple80211_assoc *asked = NULL;
	struct apple80211_assoc_ios16 *legacy = NULL;
	struct redwood_sta_join *what = NULL;
	int error;

	if (request->req_data == USER_ADDR_NULL ||
	    (request->req_len < sizeof(*asked) && request->req_len != sizeof(*legacy))) {
		return EINVAL;
	}
	asked = kalloc_data(sizeof(*asked), Z_WAITOK | Z_ZERO);
	what = kalloc_data(sizeof(*what), Z_WAITOK | Z_ZERO);
	if (asked == NULL || what == NULL) {
		error = ENOMEM;
		goto out;
	}
	if (request->req_len >= sizeof(*asked)) {
		error = copyin(request->req_data, asked, offsetof(struct apple80211_assoc, rest));
	} else {
		legacy = kalloc_data(sizeof(*legacy), Z_WAITOK | Z_ZERO);
		if (legacy == NULL) {
			error = ENOMEM;
			goto out;
		}
		error = copyin(request->req_data, legacy, offsetof(struct apple80211_assoc_ios16, rest));
		if (error == 0) {
			asked->version = legacy->version;
			asked->mode = legacy->mode;
			asked->auth_lower = legacy->auth_lower;
			asked->auth_upper = legacy->auth_upper;
			asked->ssid_length = legacy->ssid_length;
			memcpy(asked->ssid, legacy->ssid, sizeof(asked->ssid));
			memcpy(asked->bssid, legacy->bssid, sizeof(asked->bssid));
			asked->key_version = legacy->key_version;
			asked->key_length = legacy->key_length;
			asked->key_cipher = legacy->key_cipher;
			asked->key_flags = legacy->key_flags;
			asked->key_index = legacy->key_index;
			memcpy(asked->key, legacy->key, sizeof(asked->key));
		}
	}
	if (error != 0) {
		goto out;
	}
	/* (lengths and kinds only: the name, the access point and the key stay out of the log) */
	snprintf(said, said_size, " (a join: a name of %u bytes, %s access point, authentication %#x/%#x, a key of %u bytes of kind %u)",
	    asked->ssid_length, asked->bssid[0] | asked->bssid[1] | asked->bssid[2] | asked->bssid[3] | asked->bssid[4] |
	    asked->bssid[5] ? "a given" : "any", asked->auth_lower, asked->auth_upper, asked->key_length, asked->key_cipher);
	if (asked->ssid_length == 0 || asked->ssid_length > sizeof(what->ssid)) {
		error = EINVAL;
		goto out;
	}
	what->ssid_length = (uint8_t)asked->ssid_length;
	memcpy(what->ssid, asked->ssid, asked->ssid_length);
	memcpy(what->bssid, asked->bssid, sizeof(what->bssid));
	if (asked->key_length == 0 || asked->key_cipher == 0) {
		what->security = REDWOOD_STA_OPEN;
	} else if (asked->key_cipher == CIPHER_PASSPHRASE && asked->key_length >= 8 && asked->key_length <= 63) {
		what->security = REDWOOD_STA_WPA2_PSK;
		what->passphrase_length = (uint8_t)asked->key_length;
		memcpy(what->passphrase, asked->key, asked->key_length);
	} else if (asked->key_cipher == CIPHER_PMK && asked->key_length == sizeof(what->pmk)) {
		what->security = REDWOOD_STA_WPA2_PSK;
		memcpy(what->pmk, asked->key, sizeof(what->pmk));
	} else {
		error = EINVAL;
		goto out;
	}
	lck_mtx_lock(&apple80211_lock);
	join_result = 0;
	lck_mtx_unlock(&apple80211_lock);
	error = redwood_sta_ask_join(what);
out:
	if (legacy != NULL) {
		memset_s(legacy, sizeof(*legacy), 0, sizeof(*legacy));
		kfree_data(legacy, sizeof(*legacy));
	}
	if (asked != NULL) {
		memset_s(asked, sizeof(*asked), 0, sizeof(*asked));
		kfree_data(asked, sizeof(*asked));
	}
	if (what != NULL) {
		memset_s(what, sizeof(*what), 0, sizeof(*what));
		kfree_data(what, sizeof(*what));
	}
	return error;
}

static int
set(const struct apple80211req *request, char *said, size_t said_size)
{
	switch (request->req_type) {
	case 20:
		return set_join(request, said, said_size);
	case 22:                                /* leave the network */
		return redwood_sta_ask_leave();
	case 19: {                              /* the radio's power */
		struct {
			uint32_t version, radios, state[4];
		} asked;
		int error;

		if (request->req_len < sizeof(asked) || (error = copyin(request->req_data, &asked, sizeof(asked))) != 0) {
			return request->req_len < sizeof(asked) ? EINVAL : error;
		}
		snprintf(said, said_size, " (power: %s)", asked.state[0] ? "on" : "off");
		return redwood_sta_ask_power(asked.state[0] != 0);
	}
	case 10:
		return set_scan(request, said, said_size);
	case 365:                               /* SENSING_ENABLE */
	case 383:                               /* SET_PROPERTY */
	case 473:                               /* MIMO_CONFIG */
	case 481:                               /* HEARTBEAT */
	case 483:                               /* EXTERNAL_POWER_STATE */
	case 485:                               /* APP_STATE */
	case 512:                               /* INFRA_ENUMERATED */
	case 560:                               /* PROTOCOL_CLEANUP_COMPLETE */
	case 564:                               /* FILTER_MONITOR_EVENTS */
	case 582:                               /* REAL_TIME_3PARTY_APP */
		return 0;
	default:
		return EOPNOTSUPP;
	}
}

/* ---- events -------------------------------------------------------------------------------------------- */

static void
post(uint32_t code, const void *data, uint32_t length)
{
	struct kev_msg message = { .vendor_code = KEV_VENDOR_APPLE, .kev_class = KEV_IEEE80211_CLASS, .kev_subclass = 1,
		                   .event_code = code };
	char name[16];

	memcpy(name, interface_name, sizeof(name));
	message.dv[0].data_length = sizeof(name);
	message.dv[0].data_ptr = name;
	if (length != 0) {
		message.dv[1].data_length = length;
		message.dv[1].data_ptr = __DECONST(void *, data);
	}
	kev_post_msg(&message);
}

/* What the station side says has happened (bsd/dev/redwood_sta.c calls this, on its thread or the station's). */
void
redwood_apple80211_event(enum redwood_sta_event event, int status)
{
	static unsigned said;

	if (said < 200) {
		said++;
		printf("apple80211: the station says: %s, %d\n", event == REDWOOD_STA_POWER ? "power" : event == REDWOOD_STA_SCAN_DONE ?
		    "a scan is over" : event == REDWOOD_STA_JOIN_DONE ? "a join is over" : "the link", status);
	}
	switch (event) {
	case REDWOOD_STA_POWER:
		post(EVENT_POWER_CHANGED, NULL, 0);
		break;
	case REDWOOD_STA_SCAN_DONE:
		lck_mtx_lock(&apple80211_lock);
		result_next = 0;
		lck_mtx_unlock(&apple80211_lock);
		post(EVENT_SCAN_DONE, NULL, 0);
		break;
	case REDWOOD_STA_JOIN_DONE:
		lck_mtx_lock(&apple80211_lock);
		join_result = status == 0 ? 1 : status == EAUTH ? 21 : status == ETIMEDOUT ? 9 : 2;
		lck_mtx_unlock(&apple80211_lock);
		post(EVENT_ASSOC_DONE, NULL, 0);
		break;
	case REDWOOD_STA_LINK: {
		struct apple80211_link_changed link = {
			.down = status != 1,
			.involuntary = status != 1 && status != 0,
			.noise = -95,
			.reason = status != 1 && status != 0 ? 4 : 0,   /* (4: gone, not asked) */
		};
		struct redwood_sta_state *state = kalloc_data(sizeof(*state), Z_WAITOK | Z_ZERO);

		if (state != NULL) {
			redwood_sta_state(state);
			if (status == 1) {
				int snr = (int)state->bss.rssi + 95;
				link.rssi = state->bss.rssi;
				link.rssi_ext = state->bss.rssi;
				link.snr = (int8_t)(snr < 0 ? 0 : snr > 127 ? 127 : snr);
				link.per_chain_rssi[0] = (int8_t)(state->bss.rssi < -127 ? -127 :
				    state->bss.rssi > 0 ? 0 : state->bss.rssi);
				link.per_chain_noise[0] = -95;
			}
			kfree_data(state, sizeof(*state));
		}
		post(EVENT_SSID_CHANGED, NULL, 0);
		post(EVENT_BSSID_CHANGED, NULL, 0);
		post(EVENT_LINK_CHANGED, &link, sizeof(link));
		break;
	}
	}
}

/* ---- the requests as they arrive --------------------------------------------------------------------- */

/*
 * How often each kind of request came and how it fared: said when the run ends, because the
 * lines said along the way can be lost with the middle of a long log.
 */
static struct {
	int32_t type;
	bool set;
	unsigned times, answered;
	int last_error;
} kinds[96];
static unsigned kind_count;

static void
note(const struct apple80211req *request, bool is_set, int error)
{
	unsigned i;

	lck_mtx_lock(&apple80211_lock);
	for (i = 0; i < kind_count && !(kinds[i].type == request->req_type && kinds[i].set == is_set); i++) {
	}
	if (i < sizeof(kinds) / sizeof(kinds[0])) {
		if (i == kind_count) {
			kinds[kind_count++] = (typeof(kinds[0])) { .type = request->req_type, .set = is_set };
		}
		kinds[i].times++;
		kinds[i].answered += error == 0;
		kinds[i].last_error = error != 0 ? error : kinds[i].last_error;
	}
	lck_mtx_unlock(&apple80211_lock);
}

void
redwood_apple80211_summary(void)
{
	static bool said;

	if (said) {
		return;
	}
	said = true;
	for (unsigned i = 0; i < kind_count; i++) {
		printf("apple80211: in this run: %s %d (%s) %u times, answered %u times%s", kinds[i].set ? "set" : "get", kinds[i].type,
		    type_name(kinds[i].type), kinds[i].times, kinds[i].answered, kinds[i].last_error == 0 ? "\n" : "");
		if (kinds[i].last_error != 0) {
			printf("; the last refusal: %d%s\n", kinds[i].last_error, kinds[i].last_error == EOPNOTSUPP ? " (not built)" : "");
		}
	}
}

/* An Apple80211 request for the radio's interface, from the process that is running now. */
errno_t
redwood_apple80211_ioctl(u_long command, void *data)
{
	static unsigned said;
	struct apple80211req *request = data;
	char who[32] = "?", what[200] = "";
	bool is_set = command == SIOCSA80211;
	int error;

	if (command != SIOCSA80211 && command != SIOCGA80211) {
		return EOPNOTSUPP;
	}
	proc_selfname(who, sizeof(who));
	error = is_set ? set(request, what, sizeof(what)) : get(request);
	note(request, is_set, error);
	/* (a request that is repeated for ever is said a few hundred times) */
	if (said < 800) {
		said++;
		printf("apple80211: %s %s %d (%s), value %d, %u bytes%s: %s", who, is_set ? "sets" : "gets", request->req_type,
		    type_name(request->req_type), request->req_val, request->req_len, what, error == 0 ? "answered\n" : error ==
		    EOPNOTSUPP ? "REFUSED\n" : "");
		if (error != 0 && error != EOPNOTSUPP) {
			printf("error %d\n", error);
		}
	}
	return error;
}
