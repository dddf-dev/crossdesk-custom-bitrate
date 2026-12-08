#!/usr/bin/env python3
"""Apply custom WebRTC bitrate slider & fast-startup patches to deps/submodules/minirtc."""
import pathlib
import sys


def patch_file(path: pathlib.Path, replacements: list[tuple[str, str]]) -> None:
    text = path.read_text(encoding="utf-8")
    for idx, (old, new) in enumerate(replacements, 1):
        count = text.count(old)
        if count != 1:
            raise RuntimeError(
                f"{path}: replacement #{idx} expected 1 match, found {count}.\nTarget:\n{old[:200]}"
            )
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")
    print(f"Patched {path}")


def main() -> None:
    root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("deps/submodules/minirtc")

    # 1. src/common/bitrate_limits.h: raise network/encoder caps to 60 Mbps for 2-50 Mbps slider
    patch_file(
        root / "src/common/bitrate_limits.h",
        [
            (
                "inline constexpr int kDefaultMaxNetworkBitrateBps = 20'000'000;\n"
                "inline constexpr int kDefaultMaxEncoderBitrateBps = 30'000'000;",
                "inline constexpr int kDefaultMaxNetworkBitrateBps = 60'000'000;\n"
                "inline constexpr int kDefaultMaxEncoderBitrateBps = 60'000'000;",
            ),
        ],
    )

    # 2. src/qos/web/web_qos_controller.h: higher startup bitrate + SetMaxVideoBitrate API
    patch_file(
        root / "src/qos/web/web_qos_controller.h",
        [
            (
                "  static constexpr int kInitialNetworkBps = 3000000;",
                "  static constexpr int kInitialNetworkBps = 8000000;",
            ),
            (
                "    int video_bps = 2454000;",
                "    int video_bps = 6704000;",
            ),
            (
                "  Budget Update(int64_t now_ms, int queue_ms);",
                "  void SetMaxVideoBitrate(int max_video_bps, int64_t now_ms);\n"
                "  Budget Update(int64_t now_ms, int queue_ms);",
            ),
            (
                "  int64_t recovery_probe_until_ms_ = -1;",
                "  int64_t recovery_probe_until_ms_ = -1;\n"
                "  int max_video_bps_ = 0;",
            ),
        ],
    )

    # 3. src/qos/web/web_qos_controller.cpp: enforce exact user max bitrate & faster ramp-up
    patch_file(
        root / "src/qos/web/web_qos_controller.cpp",
        [
            (
                "WebQosController::Budget WebQosController::Update(int64_t now_ms,",
                "void WebQosController::SetMaxVideoBitrate(int max_video_bps, int64_t now_ms) {\n"
                "  max_video_bps_ = max_video_bps > 0\n"
                "      ? std::clamp(max_video_bps, 500000, 50000000)\n"
                "      : 0;\n"
                "  const int max_net_bps = max_video_bps_ > 0\n"
                "      ? std::clamp(static_cast<int>(max_video_bps_ / 0.85) + 96000,\n"
                "                   kMinNetworkBps, kDefaultMaxNetworkBitrateBps)\n"
                "      : kDefaultMaxNetworkBitrateBps;\n"
                "  const int target_net_bps = max_video_bps_ > 0\n"
                "      ? std::min(budget_.network_bps, max_net_bps)\n"
                "      : std::max(budget_.network_bps, kInitialNetworkBps);\n"
                "  estimator_.SetBitrates(DataRate::BitsPerSec(target_net_bps),\n"
                "                         DataRate::BitsPerSec(kMinNetworkBps),\n"
                "                         DataRate::BitsPerSec(max_net_bps),\n"
                "                         Timestamp::Millis(now_ms));\n"
                "  if (max_video_bps_ > 0) {\n"
                "    budget_.network_bps = std::min(budget_.network_bps, max_net_bps);\n"
                "    budget_.video_bps = std::min(budget_.video_bps, max_video_bps_);\n"
                "  } else {\n"
                "    probe_floor_bps_ = std::max(probe_floor_bps_, budget_.network_bps);\n"
                "  }\n"
                "}\n\n"
                "WebQosController::Budget WebQosController::Update(int64_t now_ms,",
            ),
            (
                "  const int increase =\n"
                "      static_cast<int>((budget_.network_bps * 0.15 + 10000) * seconds);",
                "  const int increase =\n"
                "      static_cast<int>((budget_.network_bps * 0.40 + 250000) * seconds);",
            ),
            (
                "  budget_.network_bps =\n"
                "      std::clamp(std::min(desired, budget_.network_bps + increase),\n"
                "                 kMinNetworkBps, kDefaultMaxNetworkBitrateBps);",
                "  const int effective_max_net_bps = max_video_bps_ > 0\n"
                "      ? std::clamp(static_cast<int>(max_video_bps_ / 0.85) + 96000,\n"
                "                   kMinNetworkBps, kDefaultMaxNetworkBitrateBps)\n"
                "      : kDefaultMaxNetworkBitrateBps;\n"
                "  budget_.network_bps =\n"
                "      std::clamp(std::min(desired, budget_.network_bps + increase),\n"
                "                 kMinNetworkBps, effective_max_net_bps);",
            ),
            (
                "  budget_.video_bps = std::max(\n"
                "      16000, static_cast<int>(budget_.network_bps * 0.85) - budget_.audio_bps);",
                "  budget_.video_bps = std::max(\n"
                "      16000, static_cast<int>(budget_.network_bps * 0.85) - budget_.audio_bps);\n"
                "  if (max_video_bps_ > 0) {\n"
                "    budget_.video_bps = std::min(budget_.video_bps, max_video_bps_);\n"
                "  }",
            ),
        ],
    )

    # 4. src/qos/web/web_media_handler.h & .cpp: expose SetMaxVideoBitrate
    patch_file(
        root / "src/qos/web/web_media_handler.h",
        [
            (
                "  void SetFrameDeadline(int deadline_ms);",
                "  void SetFrameDeadline(int deadline_ms);\n"
                "  void SetMaxVideoBitrate(int max_video_bps);",
            ),
        ],
    )
    patch_file(
        root / "src/qos/web/web_media_handler.cpp",
        [
            (
                "void WebMediaHandler::SetFrameDeadline(int deadline_ms) {\n"
                "  std::lock_guard lock(mutex_);\n"
                "  frame_deadline_ms_ = std::clamp(deadline_ms, 250, 1000);\n"
                "}",
                "void WebMediaHandler::SetFrameDeadline(int deadline_ms) {\n"
                "  std::lock_guard lock(mutex_);\n"
                "  frame_deadline_ms_ = std::clamp(deadline_ms, 250, 1000);\n"
                "}\n\n"
                "void WebMediaHandler::SetMaxVideoBitrate(int max_video_bps) {\n"
                "  std::lock_guard lock(mutex_);\n"
                "  const auto now = NowMs();\n"
                "  qos_.SetMaxVideoBitrate(max_video_bps, now);\n"
                "  budget_ = qos_.Update(now, QueueDelayLocked(now));\n"
                "}",
            ),
        ],
    )

    # 5. src/transport/datachannel_transport.h & .cpp: wire UpdateVideoBitrateLimit & avoid 720p drop
    patch_file(
        root / "src/transport/datachannel_transport.h",
        [
            (
                "  int UpdateVideoSettings(MiniRtcVideoQuality quality, int frame_rate,\n"
                "                          MiniRtcVideoDegradationPreference preference);",
                "  int UpdateVideoBitrateLimit(int max_bitrate_bps);\n"
                "  int UpdateVideoSettings(MiniRtcVideoQuality quality, int frame_rate,\n"
                "                          MiniRtcVideoDegradationPreference preference);",
            ),
            (
                "  std::atomic<int> video_frame_rate_limit_{30};",
                "  std::atomic<int> video_frame_rate_limit_{30};\n"
                "  std::atomic<int> user_max_bitrate_bps_{0};",
            ),
        ],
    )
    patch_file(
        root / "src/transport/datachannel_transport.cpp",
        [
            (
                "#include \"datachannel_transport.h\"\n#include \"video_frame_rate.h\"",
                "#include \"datachannel_transport.h\"\n#include \"bitrate_limits.h\"\n#include \"video_frame_rate.h\"",
            ),
            (
                "  media_config_.min_bitrate = 16000;",
                "  media_config_.min_bitrate = 16000;\n"
                "  media_config_.max_bitrate = kDefaultMaxEncoderBitrateBps;",
            ),
            (
                "int DataChannelTransport::UpdateVideoSettings(",
                "int DataChannelTransport::UpdateVideoBitrateLimit(int max_bitrate_bps) {\n"
                "  if (max_bitrate_bps < 0 || max_bitrate_bps > 60000000) return -1;\n"
                "  const int clamped = max_bitrate_bps > 0\n"
                "      ? std::clamp(max_bitrate_bps, 500000, 50000000)\n"
                "      : 0;\n"
                "  user_max_bitrate_bps_.store(clamped);\n"
                "  if (media_handler_) media_handler_->SetMaxVideoBitrate(clamped);\n"
                "  if (!shutdown_ && task_queue_encode_) {\n"
                "    task_queue_encode_->PostTask([weak = weak_from_this(), clamped] {\n"
                "      auto self = weak.lock();\n"
                "      if (!self || self->shutdown_) return;\n"
                "      std::shared_lock lock(self->video_streams_mutex_);\n"
                "      for (const auto& [id, stream] : self->video_streams_) {\n"
                "        if (!stream || !stream->codec_) continue;\n"
                "        auto budget = self->media_handler_->Budget(stream->ssrc_);\n"
                "        int target = std::min(budget.video_bps, stream->video_limits_.max_bitrate);\n"
                "        if (clamped > 0) target = std::min(target, clamped);\n"
                "        if (stream->applied_bitrate_ != target &&\n"
                "            stream->codec_->SetTargetBitrate(target) == 0) {\n"
                "          stream->applied_bitrate_ = target;\n"
                "        }\n"
                "      }\n"
                "    });\n"
                "  }\n"
                "  LOG_INFO(\"Web video max bitrate limit updated: {} bps\", clamped);\n"
                "  return 0;\n"
                "}\n\n"
                "int DataChannelTransport::UpdateVideoSettings(",
            ),
            (
                "    auto budget = self->media_handler_->Budget(stream->ssrc_);\n"
                "    budget.video_bps = std::min(budget.video_bps, stream->video_limits_.max_bitrate);",
                "    auto budget = self->media_handler_->Budget(stream->ssrc_);\n"
                "    budget.video_bps = std::min(budget.video_bps, stream->video_limits_.max_bitrate);\n"
                "    if (const int user_cap = self->user_max_bitrate_bps_.load(); user_cap > 0) {\n"
                "      budget.video_bps = std::min(budget.video_bps, user_cap);\n"
                "    }",
            ),
            (
                "      if (!keep_resolution)\n"
                "        self->resolution_adapter_->GetStartupResolution(",
                "      if (!keep_resolution && budget.video_bps < 4000000)\n"
                "        self->resolution_adapter_->GetStartupResolution(",
            ),
            (
                "         (upscale && now_ms - stream->last_resize_ms_ >= 5000))) {",
                "         (upscale && now_ms - stream->last_resize_ms_ >= 2000))) {",
            ),
        ],
    )

    # 6. src/pc/datachannel_connection.h & .cpp: override UpdateVideoBitrateLimit
    patch_file(
        root / "src/pc/datachannel_connection.h",
        [
            (
                "  int UpdateVideoSettings(MiniRtcVideoQuality quality, int frame_rate,\n"
                "                          MiniRtcVideoDegradationPreference preference) override;",
                "  int UpdateVideoBitrateLimit(int max_bitrate_bps) override;\n"
                "  int UpdateVideoSettings(MiniRtcVideoQuality quality, int frame_rate,\n"
                "                          MiniRtcVideoDegradationPreference preference) override;",
            ),
        ],
    )
    patch_file(
        root / "src/pc/datachannel_connection.cpp",
        [
            (
                "int DataChannelConnection::UpdateVideoSettings(",
                "int DataChannelConnection::UpdateVideoBitrateLimit(int max_bitrate_bps) {\n"
                "  return dc_ready_ && dc_transport_\n"
                "             ? dc_transport_->UpdateVideoBitrateLimit(max_bitrate_bps)\n"
                "             : -1;\n"
                "}\n\n"
                "int DataChannelConnection::UpdateVideoSettings(",
            ),
        ],
    )

    print("All minirtc patches applied cleanly!")


if __name__ == "__main__":
    main()
