#include "peer.h"

#include <atomic>
#include <chrono>
#include <cstring>
#include <memory>
#include <mutex>
#include <stdlib.h>
#include <string>

#include <rtc/rtc.hpp>

namespace {
#ifdef RD_TESTING
class Drop final : public rtc::MediaHandler {
    int every, count = 0;
public:
    explicit Drop(int every) : every(every) {}
    void outgoing(rtc::message_vector &messages, const rtc::message_callback &) override {
        rtc::message_vector kept;
        for (auto &message : messages)
            if (message->type == rtc::Message::Control || ++count % every) kept.push_back(message);
        messages.swap(kept);
    }
};
#endif

struct Shared {
    std::mutex lock;
    std::string answer;
    std::atomic<int> state{RD_PEER_WAITING};
    std::atomic<bool> keyframe{false};
};
}

struct rd_peer {
    std::shared_ptr<Shared> shared = std::make_shared<Shared>();
    std::shared_ptr<rtc::PeerConnection> connection;
    std::shared_ptr<rtc::Track> track;
};

rd_peer *rd_peer_create(const char *offer, const char *address, const char *mid, int type, int rtx_type, const char *format) {
    auto peer = std::make_unique<rd_peer>();
    try {
        rtc::InitLogger(rtc::LogLevel::None);
        rtc::Configuration config;
        config.bindAddress = address;
        peer->connection = std::make_shared<rtc::PeerConnection>(config);
        auto shared = peer->shared;
        std::weak_ptr<rtc::PeerConnection> weak = peer->connection;
        peer->connection->onStateChange([shared](rtc::PeerConnection::State state) {
            using State = rtc::PeerConnection::State;
            if (state == State::Connected) shared->state = RD_PEER_CONNECTED;
            else if (state == State::Failed || state == State::Closed) shared->state = RD_PEER_FAILED;
        });
        peer->connection->onGatheringStateChange([shared, weak](rtc::PeerConnection::GatheringState state) {
            auto connection = weak.lock();
            if (state != rtc::PeerConnection::GatheringState::Complete || !connection) return;
            if (auto description = connection->localDescription()) {
                std::lock_guard guard(shared->lock);
                shared->answer = std::string(*description);
            }
        });

        const rtc::SSRC ssrc = arc4random_uniform(0x7ffffffe) + 1, rtx = ssrc + 1;
        rtc::Description::Video video(mid, rtc::Description::Direction::SendOnly);
        video.addH264Codec(type, std::string(format));
        video.addSSRC(ssrc, std::string("rd-web"), std::string("rd-web"), std::string("screen"));
        if (rtx_type) {
            video.addRtxCodec(rtx_type, type, rtc::H264RtpPacketizer::ClockRate);
            video.addRtxSSRC(ssrc, rtx, std::string("rd-web"));
        }
        peer->track = peer->connection->addTrack(video);
        auto rtp = std::make_shared<rtc::RtpPacketizationConfig>(ssrc, "rd-web", type, rtc::H264RtpPacketizer::ClockRate);
        auto packets = std::make_shared<rtc::H264RtpPacketizer>(rtc::NalUnit::Separator::Length, rtp, 1120);
        packets->addToChain(std::make_shared<rtc::RtcpSrReporter>(rtp));
        packets->addToChain(std::make_shared<rtc::RtcpNackResponder>(4096));
        packets->addToChain(std::make_shared<rtc::PliHandler>([shared] { shared->keyframe = true; }));
#ifdef RD_TESTING
        if (const char *every = getenv("RD_TEST_DROP")) packets->addToChain(std::make_shared<Drop>(atoi(every)));
#endif
        peer->track->setMediaHandler(packets);
        peer->connection->setRemoteDescription(rtc::Description(offer, rtc::Description::Type::Offer));
        return peer.release();
    } catch (...) {
        return nullptr;
    }
}

int rd_peer_answer(rd_peer *peer, char *buffer, int capacity) {
    std::lock_guard guard(peer->shared->lock);
    const auto &answer = peer->shared->answer;
    if (answer.empty() || (int)answer.size() >= capacity) return 0;
    std::memcpy(buffer, answer.c_str(), answer.size() + 1);
    return (int)answer.size();
}

int rd_peer_state(rd_peer *peer) {
    int state = peer->shared->state;
    return state == RD_PEER_CONNECTED && !peer->track->isOpen() ? RD_PEER_WAITING : state;
}

int rd_peer_take_keyframe_request(rd_peer *peer) { return peer->shared->keyframe.exchange(false); }

int rd_peer_send(rd_peer *peer, const uint8_t *data, int size, double seconds) {
    try {
        peer->track->sendFrame(reinterpret_cast<const rtc::byte *>(data), (size_t)size,
                               rtc::FrameInfo(std::chrono::duration<double>(seconds)));
        return 1;
    } catch (...) {
        return 0;
    }
}

void rd_peer_destroy(rd_peer *peer) {
    if (!peer) return;
    try {
        peer->connection->resetCallbacks();
        peer->connection->close();
    } catch (...) {
    }
    delete peer;
}
