/*
 * SylvaEcho gateway, Zephyr version (XIAO ESP32S3 + Wio-SX1262)
 *
 * - LoRa: continuous receive with lora_recv_async() on the node's channel.
 *   The callback only queues the packet; the main thread decodes it.
 * - Every report becomes one JSON line on the console (USB serial).
 * - With Wi-Fi and an MQTT broker configured (secrets.conf), each report is
 *   published to sylvaecho/<gw>/<node>/<type>, QoS 0, where <gw> is the gateway's
 *   own identity, gw-<12 hex digits of its Wi-Fi MAC> (e.g. gw-744dbd95b468).
 *   That is also its MQTT client id and user name; the password comes from the
 *   Canopy dashboard (register the MAC there). The broker only lets a gateway
 *   publish under its own name.
 * - sylvaecho/<gw>/status: "online" (retained) once connected, and the broker
 *   publishes "offline" (retained, last will) when the gateway drops off.
 *   sylvaecho/<gw>/stats every 10 minutes.
 * - MQTT over TLS (CONFIG_GW_MQTT_TLS, port 8883) to the cloud broker, verified
 *   against the ISRG roots of Let's Encrypt (ca_certs.h) and the host name.
 *
 * Radio settings must match Firmware/src/config.h on the node: SF10, BW 125 kHz,
 * CR 4/5, preamble 8, private sync word (public_network = false), CRC on.
 */
#include <errno.h>
#include <stdio.h>
#include <string.h>

#include <zephyr/kernel.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/lora.h>
#include <zephyr/logging/log.h>
#include <zephyr/net/dhcpv4.h>
#include <zephyr/net/mqtt.h>
#include <zephyr/net/net_if.h>
#include <zephyr/net/net_mgmt.h>
#include <zephyr/net/socket.h>
#include <zephyr/net/tls_credentials.h>
#include <zephyr/net/wifi_mgmt.h>
#include <zephyr/version.h>

#include "ca_certs.h"
#include "decode.h"

LOG_MODULE_REGISTER(gateway, LOG_LEVEL_INF);

/* ---------------------------------------------------------------- LED */

/* The XIAO's orange user LED (GPIO21) flashes once for every node report. */
static const struct gpio_dt_spec led = GPIO_DT_SPEC_GET_OR(DT_ALIAS(led0), gpios, {0});
static int64_t led_off_at;

static void led_flash(void)
{
	if (led.port) {
		gpio_pin_set_dt(&led, 1);
		led_off_at = k_uptime_get() + 80;
	}
}

static void led_service(void)
{
	if (led_off_at && k_uptime_get() >= led_off_at) {
		gpio_pin_set_dt(&led, 0);
		led_off_at = 0;
	}
}

/* --------------------------------------------------------------- LoRa */

struct rx_packet {
	uint8_t len;
	int16_t rssi;
	int8_t snr;
	uint8_t data[64];
};

K_MSGQ_DEFINE(rx_q, sizeof(struct rx_packet), 8, 4);

static const struct device *const lora = DEVICE_DT_GET(DT_ALIAS(lora0));
static uint32_t rx_count, rx_bad, rx_dup, rx_drop;

static void on_lora_rx(const struct device *dev, uint8_t *data, uint16_t size, int16_t rssi,
		       int8_t snr, void *user_data)
{
	struct rx_packet p;

	ARG_UNUSED(dev);
	ARG_UNUSED(user_data);
	p.len = size > sizeof(p.data) ? sizeof(p.data) : size;
	p.rssi = rssi;
	p.snr = snr;
	memcpy(p.data, data, p.len);
	if (k_msgq_put(&rx_q, &p, K_NO_WAIT) != 0) {
		rx_drop++;
	}
}

static int lora_start(void)
{
	struct lora_modem_config c = {};

	if (!device_is_ready(lora)) {
		LOG_ERR("SX1262 not ready: check the Wio-SX1262 board and overlay");
		return -ENODEV;
	}
	c.frequency = CONFIG_GW_LORA_FREQ_HZ;
	c.bandwidth = BW_125_KHZ;
	c.datarate = SF_10;
	c.coding_rate = CR_4_5;
	c.preamble_len = 8;
	c.tx_power = 14;
	c.tx = false;
	c.iq_inverted = false;
	c.public_network = false;

	int err = lora_config(lora, &c);

	if (!err) {
		err = lora_recv_async(lora, on_lora_rx, NULL);
	}
	LOG_INF("LoRa: listening on %u Hz SF10 BW125 (%d)", CONFIG_GW_LORA_FREQ_HZ, err);
	return err;
}

/* Duplicate filter: last sequence number per node. */
struct seen {
	uint16_t node, seq;
	bool used;
};
static struct seen seen_tab[16];

static bool is_duplicate(uint16_t node, uint16_t seq)
{
	struct seen *free_slot = NULL;

	for (struct seen &s : seen_tab) {
		if (s.used && s.node == node) {
			bool dup = s.seq == seq;

			s.seq = seq;
			return dup;
		}
		if (!s.used && !free_slot) {
			free_slot = &s;
		}
	}
	struct seen *slot = free_slot ? free_slot : &seen_tab[node % ARRAY_SIZE(seen_tab)];

	*slot = {node, seq, true};
	return false;
}

/* --------------------------------------------------------- identity */

/* gw-<12 hex digits of the Wi-Fi MAC>: MQTT client id, user name and topic level. */
static char gw_id[16] = "gw-unknown";

static void make_gateway_id(void)
{
	struct net_if *ifc = net_if_get_default();
	struct net_linkaddr *la = ifc ? net_if_get_link_addr(ifc) : NULL;

	if (!la || la->len != 6) {
		LOG_ERR("no Wi-Fi MAC address: the gateway cannot log in to the broker");
		return;
	}
	snprintf(gw_id, sizeof(gw_id), "gw-%02x%02x%02x%02x%02x%02x", la->addr[0], la->addr[1],
		 la->addr[2], la->addr[3], la->addr[4], la->addr[5]);
	printk("# gateway %s, Wi-Fi MAC %02x:%02x:%02x:%02x:%02x:%02x "
	       "(register this MAC in the Canopy dashboard)\n",
	       gw_id, la->addr[0], la->addr[1], la->addr[2], la->addr[3], la->addr[4],
	       la->addr[5]);
	if (strlen(CONFIG_GW_MQTT_USER) && strcmp(CONFIG_GW_MQTT_USER, gw_id) != 0) {
		LOG_WRN("CONFIG_GW_MQTT_USER \"%s\" ignored: this board logs in as %s",
			CONFIG_GW_MQTT_USER, gw_id);
	}
}

/* ------------------------------------------------------------ Wi-Fi */

#if KERNEL_VERSION_NUMBER >= ZEPHYR_VERSION(4, 2, 0)
typedef uint64_t mgmt_event_t;
#else
typedef uint32_t mgmt_event_t;
#endif

static struct net_mgmt_event_callback wifi_cb, ip_cb, scan_cb;
static struct net_if *iface;
static volatile bool wifi_up, ip_up, scan_done;
static int64_t wifi_retry_at;

/* What the last scan saw of our network (strongest access point). */
static struct {
	bool found;
	enum wifi_security_type security;
	uint8_t channel;
	int8_t rssi;
	uint16_t networks;
} ap;

static bool wifi_configured(void)
{
	return strlen(CONFIG_GW_WIFI_SSID) > 0;
}

/* Scan first: it shows whether the network is in range and which security it uses. */
static void wifi_scan(void)
{
	ap.found = false;
	ap.networks = 0;
	scan_done = false;

	int err = net_mgmt(NET_REQUEST_WIFI_SCAN, iface, NULL, 0);

	if (err) {
		LOG_WRN("Wi-Fi: scan failed to start (%d), connecting anyway", err);
		scan_done = true;
	}
	wifi_retry_at = k_uptime_get() + 20000; /* start over if nothing happens */
}

static void wifi_connect(void)
{
	struct wifi_connect_req_params p = {};

	p.ssid = (const uint8_t *)CONFIG_GW_WIFI_SSID;
	p.ssid_length = strlen(CONFIG_GW_WIFI_SSID);
	p.psk = (const uint8_t *)CONFIG_GW_WIFI_PSK;
	p.psk_length = strlen(CONFIG_GW_WIFI_PSK);
	if (!p.psk_length) {
		p.security = WIFI_SECURITY_TYPE_NONE;
	} else if (ap.found && ap.security == WIFI_SECURITY_TYPE_SAE) {
		p.security = WIFI_SECURITY_TYPE_SAE_AUTO; /* WPA3-only network */
	} else {
		p.security = WIFI_SECURITY_TYPE_PSK;      /* WPA2, or WPA2/WPA3 mixed */
	}
	p.channel = ap.found ? ap.channel : WIFI_CHANNEL_ANY;
	p.band = WIFI_FREQ_BAND_2_4_GHZ;
	p.mfp = WIFI_MFP_OPTIONAL;

	int err = net_mgmt(NET_REQUEST_WIFI_CONNECT, iface, &p, sizeof(p));

	LOG_INF("Wi-Fi: connecting to %s as %s (%d)", CONFIG_GW_WIFI_SSID,
		wifi_security_txt(p.security), err);
	wifi_retry_at = k_uptime_get() + 20000; /* retry if no result in 20 s */
}

static const char *wifi_fail_txt(int status)
{
	switch (status) {
	case WIFI_STATUS_CONN_WRONG_PASSWORD:
		return "wrong password";
	case WIFI_STATUS_CONN_TIMEOUT:
		return "no answer to authentication: password, security mode or signal";
	case WIFI_STATUS_CONN_AP_NOT_FOUND:
		return "network not found or its security is not supported";
	default:
		return "refused";
	}
}

static void on_scan_event(struct net_mgmt_event_callback *cb, mgmt_event_t event,
			  struct net_if *ifc)
{
	ARG_UNUSED(ifc);
	if (event == NET_EVENT_WIFI_SCAN_RESULT) {
		const struct wifi_scan_result *r = (const struct wifi_scan_result *)cb->info;

		ap.networks++;
		if (r->ssid_length == strlen(CONFIG_GW_WIFI_SSID) &&
		    memcmp(r->ssid, CONFIG_GW_WIFI_SSID, r->ssid_length) == 0 &&
		    (!ap.found || r->rssi > ap.rssi)) {
			ap.found = true;
			ap.security = r->security;
			ap.channel = r->channel;
			ap.rssi = r->rssi;
		}
	} else if (event == NET_EVENT_WIFI_SCAN_DONE) {
		scan_done = true;
	}
}

static void on_wifi_event(struct net_mgmt_event_callback *cb, mgmt_event_t event,
			  struct net_if *ifc)
{
	ARG_UNUSED(ifc);
	if (event == NET_EVENT_WIFI_CONNECT_RESULT) {
		const struct wifi_status *st = (const struct wifi_status *)cb->info;

		if (st->status == 0) {
			wifi_up = true;
			wifi_retry_at = 0;
			LOG_INF("Wi-Fi: connected, requesting an address");
			net_dhcpv4_start(iface);
		} else {
			LOG_WRN("Wi-Fi: connect failed (%d, %s)", st->status, wifi_fail_txt(st->status));
			wifi_retry_at = k_uptime_get() + 10000;
		}
	} else if (event == NET_EVENT_WIFI_DISCONNECT_RESULT) {
		wifi_up = false;
		ip_up = false;
		LOG_WRN("Wi-Fi: disconnected");
		wifi_retry_at = k_uptime_get() + 5000;
	}
}

static void on_ip_event(struct net_mgmt_event_callback *cb, mgmt_event_t event,
			struct net_if *ifc)
{
	ARG_UNUSED(cb);
	ARG_UNUSED(ifc);
	if (event == NET_EVENT_IPV4_ADDR_ADD) {
		ip_up = true;
		LOG_INF("Wi-Fi: got an IPv4 address");
	}
}

static void wifi_start(void)
{
	if (!wifi_configured()) {
		LOG_INF("Wi-Fi: no SSID set, serial output only");
		return;
	}
	iface = net_if_get_default();
	net_mgmt_init_event_callback(&wifi_cb, on_wifi_event,
				     NET_EVENT_WIFI_CONNECT_RESULT | NET_EVENT_WIFI_DISCONNECT_RESULT);
	net_mgmt_add_event_callback(&wifi_cb);
	net_mgmt_init_event_callback(&ip_cb, on_ip_event, NET_EVENT_IPV4_ADDR_ADD);
	net_mgmt_add_event_callback(&ip_cb);
	net_mgmt_init_event_callback(&scan_cb, on_scan_event,
				     NET_EVENT_WIFI_SCAN_RESULT | NET_EVENT_WIFI_SCAN_DONE);
	net_mgmt_add_event_callback(&scan_cb);
	wifi_scan();
}

static void wifi_service(void)
{
	if (!wifi_configured() || wifi_up) {
		return;
	}
	if (scan_done) {
		scan_done = false;
		if (ap.found) {
			LOG_INF("Wi-Fi: %s on channel %u, %d dBm, %s", CONFIG_GW_WIFI_SSID, ap.channel,
				ap.rssi, wifi_security_txt(ap.security));
		} else {
			LOG_WRN("Wi-Fi: %s not among %u networks seen: is it 2.4 GHz and in range? "
				"Trying anyway", CONFIG_GW_WIFI_SSID, ap.networks);
		}
		wifi_connect();
	} else if (wifi_retry_at && k_uptime_get() >= wifi_retry_at) {
		wifi_scan();
	}
}

/* ------------------------------------------------------------- MQTT */

static struct mqtt_client client;
static struct sockaddr_storage broker;
static uint8_t mqtt_rx_buf[256];
static uint8_t mqtt_tx_buf[1536];
static struct mqtt_utf8 mqtt_user, mqtt_pass;
static char status_topic[40];
static struct mqtt_topic will_topic;
static struct mqtt_utf8 will_message;
static bool mqtt_connected, mqtt_open, announce_online;
static int64_t mqtt_retry_at;
static uint16_t msg_id = 1;

static bool mqtt_configured(void)
{
	return strlen(CONFIG_GW_MQTT_HOST) > 0;
}

static void mqtt_evt(struct mqtt_client *c, const struct mqtt_evt *evt)
{
	ARG_UNUSED(c);
	switch (evt->type) {
	case MQTT_EVT_CONNACK:
		mqtt_connected = evt->result == 0;
		announce_online = mqtt_connected;
		if (mqtt_connected) {
			LOG_INF("MQTT: connected to %s as %s", CONFIG_GW_MQTT_HOST, gw_id);
		} else {
			/* 4 = bad user name or password, 5 = not authorised */
			LOG_WRN("MQTT: refused (%d): is %s registered in the dashboard, and is "
				"CONFIG_GW_MQTT_PASS its password?", evt->result, gw_id);
		}
		break;
	case MQTT_EVT_DISCONNECT:
		mqtt_connected = false;
		mqtt_open = false;
		LOG_WRN("MQTT: disconnected");
		break;
	default:
		break;
	}
}

static int resolve_broker(void)
{
	struct zsock_addrinfo hints = {};
	struct zsock_addrinfo *res = NULL;
	char port[8];

	hints.ai_family = AF_INET;
	hints.ai_socktype = SOCK_STREAM;
	snprintf(port, sizeof(port), "%d", CONFIG_GW_MQTT_PORT);

	int err = zsock_getaddrinfo(CONFIG_GW_MQTT_HOST, port, &hints, &res);

	if (err || !res) {
		LOG_WRN("MQTT: cannot resolve %s (%d)", CONFIG_GW_MQTT_HOST, err);
		return -EHOSTUNREACH;
	}
	memcpy(&broker, res->ai_addr, res->ai_addrlen);
	zsock_freeaddrinfo(res);
	return 0;
}

#if defined(CONFIG_GW_MQTT_TLS)
enum { TAG_ISRG_X2 = 1, TAG_ISRG_X1 = 2 };
static const sec_tag_t sec_tags[] = {TAG_ISRG_X2, TAG_ISRG_X1};

static int tls_setup(void)
{
	int err = tls_credential_add(TAG_ISRG_X2, TLS_CREDENTIAL_CA_CERTIFICATE, isrg_root_x2,
				     sizeof(isrg_root_x2));

	if (!err) {
		err = tls_credential_add(TAG_ISRG_X1, TLS_CREDENTIAL_CA_CERTIFICATE, isrg_root_x1,
					 sizeof(isrg_root_x1));
	}
	if (err) {
		LOG_ERR("TLS: cannot load the root certificates (%d)", err);
	}
	return err;
}
#endif

static int mqtt_sock(void)
{
#if defined(CONFIG_GW_MQTT_TLS)
	return client.transport.tls.sock;
#else
	return client.transport.tcp.sock;
#endif
}

static void mqtt_start(void)
{
	if (resolve_broker() != 0) {
		return;
	}
	mqtt_client_init(&client);
	client.broker = &broker;
	client.evt_cb = mqtt_evt;
	client.client_id.utf8 = (const uint8_t *)gw_id;
	client.client_id.size = strlen(gw_id);
	client.protocol_version = MQTT_VERSION_3_1_1;
	client.rx_buf = mqtt_rx_buf;
	client.rx_buf_size = sizeof(mqtt_rx_buf);
	client.tx_buf = mqtt_tx_buf;
	client.tx_buf_size = sizeof(mqtt_tx_buf);

	/* Log in as gw-<MAC>, with the password the dashboard issued for this MAC. */
	mqtt_user.utf8 = (const uint8_t *)gw_id;
	mqtt_user.size = strlen(gw_id);
	mqtt_pass.utf8 = (const uint8_t *)CONFIG_GW_MQTT_PASS;
	mqtt_pass.size = strlen(CONFIG_GW_MQTT_PASS);
	client.user_name = &mqtt_user;
	client.password = mqtt_pass.size ? &mqtt_pass : NULL;

	/* Last will: the broker marks this gateway offline if it drops off. */
	snprintf(status_topic, sizeof(status_topic), "sylvaecho/%s/status", gw_id);
	will_topic.topic.utf8 = (const uint8_t *)status_topic;
	will_topic.topic.size = strlen(status_topic);
	will_topic.qos = MQTT_QOS_1_AT_LEAST_ONCE;
	will_message.utf8 = (const uint8_t *)"offline";
	will_message.size = strlen("offline");
	client.will_topic = &will_topic;
	client.will_message = &will_message;
	client.will_retain = 1;

#if defined(CONFIG_GW_MQTT_TLS)
	struct mqtt_sec_config *tls = &client.transport.tls.config;

	client.transport.type = MQTT_TRANSPORT_SECURE;
	tls->peer_verify = TLS_PEER_VERIFY_REQUIRED;
	tls->cipher_list = NULL;
	tls->sec_tag_list = sec_tags;
	tls->sec_tag_count = ARRAY_SIZE(sec_tags);
	tls->hostname = CONFIG_GW_MQTT_HOST; /* SNI and certificate name check */
#else
	client.transport.type = MQTT_TRANSPORT_NON_SECURE;
#endif

	LOG_INF("MQTT: connecting to %s:%d%s as %s", CONFIG_GW_MQTT_HOST, CONFIG_GW_MQTT_PORT,
		IS_ENABLED(CONFIG_GW_MQTT_TLS) ? " (TLS)" : "", gw_id);

	int err = mqtt_connect(&client);

	if (err) {
		LOG_WRN("MQTT: connect to %s failed (%d)%s", CONFIG_GW_MQTT_HOST, err,
			err == -ECONNREFUSED ? ": port closed (firewall?)" : "");
		return;
	}
	mqtt_open = true;
}

static void mqtt_service(void)
{
	if (!mqtt_configured() || !ip_up) {
		return;
	}
	if (!mqtt_open) {
		if (k_uptime_get() >= mqtt_retry_at) {
			mqtt_retry_at = k_uptime_get() + 5000;
			mqtt_start();
		}
		return;
	}

	struct zsock_pollfd fds = { .fd = mqtt_sock(), .events = ZSOCK_POLLIN };

	if (zsock_poll(&fds, 1, 0) > 0) {
		if (mqtt_input(&client) != 0) {
			mqtt_abort(&client);
			mqtt_open = mqtt_connected = false;
			return;
		}
	}
	if (mqtt_connected) {
		if (announce_online) {
			struct mqtt_publish_param p = {};

			announce_online = false;
			p.message.topic.qos = MQTT_QOS_0_AT_MOST_ONCE;
			p.message.topic.topic.utf8 = (const uint8_t *)status_topic;
			p.message.topic.topic.size = strlen(status_topic);
			p.message.payload.data = (uint8_t *)"online";
			p.message.payload.len = strlen("online");
			p.message_id = msg_id++;
			p.retain_flag = 1;
			mqtt_publish(&client, &p);
		}
		mqtt_live(&client);
	}
}

static void mqtt_send(const char *topic, const char *payload, size_t len)
{
	if (!mqtt_connected) {
		return;
	}
	struct mqtt_publish_param p = {};

	p.message.topic.qos = MQTT_QOS_0_AT_MOST_ONCE;
	p.message.topic.topic.utf8 = (const uint8_t *)topic;
	p.message.topic.topic.size = strlen(topic);
	p.message.payload.data = (uint8_t *)payload;
	p.message.payload.len = len;
	p.message_id = msg_id++;

	int err = mqtt_publish(&client, &p);

	if (err) {
		LOG_WRN("MQTT: publish failed (%d)", err);
	}
}

/* ------------------------------------------------------------- main */

static void handle(const struct rx_packet *p)
{
	Report r;
	static char json[1024];

	rx_count++;
	if (!decode_report(p->data, p->len, &r)) {
		rx_bad++;
		printk("# foreign packet, %u bytes (rssi %d)\n", p->len, p->rssi);
		return;
	}
	if (is_duplicate(r.node_id, r.seq)) {
		rx_dup++;
		return;
	}

	size_t n = report_to_json(r, p->rssi, (float)p->snr, json, sizeof(json));

	if (n == 0) {
		printk("# json buffer too small\n");
		return;
	}
	printk("%s\n", json);
	led_flash();

	char topic[64];

	snprintf(topic, sizeof(topic), "sylvaecho/%s/%u/%s", gw_id, r.node_id, msg_type_name(r.type));
	mqtt_send(topic, json, n);
}

int main(void)
{
	printk("# SylvaEcho gateway (Zephyr %s)\n", KERNEL_VERSION_STRING);
	if (led.port && gpio_is_ready_dt(&led)) {
		gpio_pin_configure_dt(&led, GPIO_OUTPUT_INACTIVE);
	}

	make_gateway_id();
#if defined(CONFIG_GW_MQTT_TLS)
	tls_setup();
#endif
	if (lora_start() != 0) {
		return 0;
	}
	wifi_start();

	int64_t next_stats = k_uptime_get() + 600000;

	while (true) {
		struct rx_packet p;

		if (k_msgq_get(&rx_q, &p, K_MSEC(200)) == 0) {
			handle(&p);
		}
		wifi_service();
		mqtt_service();
		led_service();

		if (k_uptime_get() >= next_stats) {
			char s[160];

			next_stats += 600000;
			snprintf(s, sizeof(s),
				 "{\"gateway\":\"stats\",\"rx\":%u,\"bad\":%u,\"dup\":%u,\"dropped\":%u,"
				 "\"wifi\":%s,\"uptime_s\":%u}",
				 rx_count, rx_bad, rx_dup, rx_drop, ip_up ? "true" : "false",
				 (unsigned)(k_uptime_get() / 1000));
			printk("%s\n", s);
			char stats_topic[40];

			snprintf(stats_topic, sizeof(stats_topic), "sylvaecho/%s/stats", gw_id);
			mqtt_send(stats_topic, s, strlen(s));
		}
	}
	return 0;
}
