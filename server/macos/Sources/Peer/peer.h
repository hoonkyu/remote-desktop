#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef struct rd_peer rd_peer;
enum { RD_PEER_WAITING = 0, RD_PEER_CONNECTED = 1, RD_PEER_FAILED = 2 };

rd_peer *rd_peer_create(const char *offer, const char *address, const char *mid, int type, int rtx_type, const char *format);
int rd_peer_answer(rd_peer *peer, char *buffer, int capacity);
int rd_peer_state(rd_peer *peer);
int rd_peer_take_keyframe_request(rd_peer *peer);
int rd_peer_send(rd_peer *peer, const uint8_t *data, int size, double seconds);
void rd_peer_destroy(rd_peer *peer);

#ifdef __cplusplus
}
#endif
