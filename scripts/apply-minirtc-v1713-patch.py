#!/usr/bin/env python3
"""Apply custom CrossDesk v1.7.13-4 patches onto MiniRTC c21198257bff6e130f572de8a326f3860ba0b75c:
1. 2-50 Mbps web bitrate slider ceiling (60 Mbps cap) & faster startup/ramp
2. AMD HEVC PeakConstrainedVBR (mode 1) with CBR fallback & readback logging
3. Rate-limited / state-change LOG_INFO QoS, RTCP, pacer, encoder & rebuild diagnostics

Note: Upstream MiniRTC c2119825 already declares MiniRtcUpdateVideoBitrateLimit
in minirtc.h / minirtc_inner.cpp / connection_interface.h / peer_connection.*,
so we only wire DataChannelConnection -> DataChannelTransport -> WebMediaHandler -> WebQosController.
"""
import pathlib
import sys


def patch_file(path: pathlib.Path, replacements: list[tuple[str, str]]) -> None:
    text = path.read_text(encoding="utf-8")
    for idx, (old, new) in enumerate(replacements, 1):
        count = text.count(old)
        if count != 1:
            raise RuntimeError(
                f"{path}: replacement #{idx} expected 1 match, found {count}.\nTarget:\n{old[:240]}"
            )
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")
    print(f"Patched {path}")


def main() -> None:
    root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("deps/submodules/minirtc")

    # 1. src/common/bitrate_limits.h: raise default caps to 60 Mbps for 2-50 Mbps slider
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

    # 2. src/media/video/encode/wmf/wmf_video_encoder.cpp: AMD HEVC PeakConstrainedVBR + CBR fallback + readback + rebuild log
    patch_file(
        root / "src/media/video/encode/wmf/wmf_video_encoder.cpp",
        [
            (
                "  HRESULT Configure(IMFActivate* activation, ID3D11Device* encoder_device,\n"
                "                    bool configure_buffer,\n"
                "                    bool* applied_tuning = nullptr,\n"
                "                    bool* applied_reference_limit = nullptr) {\n"
                "    WCHAR vendor[32]{};\n"
                "    const bool has_vendor = SUCCEEDED(activation->GetString(\n"
                "        MFT_ENUM_HARDWARE_VENDOR_ID_Attribute, vendor, ARRAYSIZE(vendor), nullptr));\n"
                "    const bool is_quick_sync = has_vendor && _wcsicmp(vendor, L\"VEN_8086\") == 0;",
                "  HRESULT Configure(IMFActivate* activation, ID3D11Device* encoder_device,\n"
                "                    bool configure_buffer,\n"
                "                    bool* applied_tuning = nullptr,\n"
                "                    bool* applied_reference_limit = nullptr,\n"
                "                    bool allow_amd_hevc_vbr = true,\n"
                "                    bool* applied_amd_hevc_vbr = nullptr) {\n"
                "    WCHAR vendor[32]{};\n"
                "    const bool has_vendor = SUCCEEDED(activation->GetString(\n"
                "        MFT_ENUM_HARDWARE_VENDOR_ID_Attribute, vendor, ARRAYSIZE(vendor), nullptr));\n"
                "    const bool is_quick_sync = has_vendor && _wcsicmp(vendor, L\"VEN_8086\") == 0;\n"
                "    const bool is_amd_encoder =\n"
                "        capture_vendor_ == kAmdAdapterVendorId ||\n"
                "        D3D11AdapterVendorId(encoder_device) == kAmdAdapterVendorId ||\n"
                "        (has_vendor && _wcsicmp(vendor, L\"VEN_1002\") == 0);\n"
                "    const bool request_amd_hevc_vbr =\n"
                "        allow_amd_hevc_vbr && codec_ == VideoCodecType::H265 && is_amd_encoder;\n"
                "    is_amd_encoder_ = is_amd_encoder;",
            ),
            (
                "    hr = SetUint(api_.Get(), CODECAPI_AVEncCommonRateControlMode,\n"
                "                 eAVEncCommonRateControlMode_CBR);\n"
                "    if (FAILED(hr)) return hr;",
                "    ULONG requested_rc_mode = request_amd_hevc_vbr\n"
                "        ? static_cast<ULONG>(eAVEncCommonRateControlMode_PeakConstrainedVBR)\n"
                "        : static_cast<ULONG>(eAVEncCommonRateControlMode_CBR);\n"
                "    HRESULT vbr_hr = S_OK;\n"
                "    bool vbr_fallback_cbr = false;\n"
                "    hr = SetUint(api_.Get(), CODECAPI_AVEncCommonRateControlMode,\n"
                "                 requested_rc_mode);\n"
                "    if (FAILED(hr) && request_amd_hevc_vbr) {\n"
                "      vbr_hr = hr;\n"
                "      vbr_fallback_cbr = true;\n"
                "      LOG_WARN(\"AMD HEVC PeakConstrainedVBR SetValue failed (0x{:08x}); \"\n"
                "               \"falling back to CBR\",\n"
                "               static_cast<uint32_t>(hr));\n"
                "      requested_rc_mode = static_cast<ULONG>(eAVEncCommonRateControlMode_CBR);\n"
                "      hr = SetUint(api_.Get(), CODECAPI_AVEncCommonRateControlMode,\n"
                "                   requested_rc_mode);\n"
                "    }\n"
                "    if (FAILED(hr)) return hr;\n"
                "    if (applied_amd_hevc_vbr) {\n"
                "      *applied_amd_hevc_vbr = request_amd_hevc_vbr && !vbr_fallback_cbr;\n"
                "    }",
            ),
            (
                "    VARIANT speed{};\n"
                "    const HRESULT read_hr = api_->GetValue(&CODECAPI_AVEncCommonQualityVsSpeed,\n"
                "                                           &speed);\n"
                "    LOG_INFO(\"WMF encoder speed: requested={} readback={} set_status=0x{:08x}\",\n"
                "             quality_vs_speed,\n"
                "             read_hr == S_OK && speed.vt == VT_UI4 ? int64_t(speed.ulVal) : -1,\n"
                "             static_cast<uint32_t>(speed_hr));\n"
                "    VariantClear(&speed);",
                "    VARIANT speed{};\n"
                "    const HRESULT read_hr = api_->GetValue(&CODECAPI_AVEncCommonQualityVsSpeed,\n"
                "                                           &speed);\n"
                "    LOG_INFO(\"WMF encoder speed: requested={} readback={} set_status=0x{:08x}\",\n"
                "             quality_vs_speed,\n"
                "             read_hr == S_OK && speed.vt == VT_UI4 ? int64_t(speed.ulVal) : -1,\n"
                "             static_cast<uint32_t>(speed_hr));\n"
                "    VariantClear(&speed);\n"
                "    VARIANT rc_mode{};\n"
                "    const HRESULT rc_read_hr =\n"
                "        api_->GetValue(&CODECAPI_AVEncCommonRateControlMode, &rc_mode);\n"
                "    const int64_t rc_actual =\n"
                "        rc_read_hr == S_OK && rc_mode.vt == VT_UI4 ? int64_t(rc_mode.ulVal) : -1;\n"
                "    LOG_INFO(\"WMF encoder rate control: codec={} amd={} requested={} readback={} \"\n"
                "             \"fallback_cbr={} vbr_status=0x{:08x} readback_status=0x{:08x} \"\n"
                "             \"init_bitrate={}\",\n"
                "             CodecName(), is_amd_encoder, requested_rc_mode, rc_actual,\n"
                "             vbr_fallback_cbr, static_cast<uint32_t>(vbr_hr),\n"
                "             static_cast<uint32_t>(rc_read_hr), config_.init_bitrate);\n"
                "    VariantClear(&rc_mode);",
            ),
            (
                "    bool applied_tuning = false;\n"
                "    bool applied_reference_limit = false;\n"
                "    const auto retry = [&](bool configure_buffer, bool* tuning = nullptr) {\n"
                "      Reset();\n"
                "      const HRESULT shutdown_hr = activation->ShutdownObject();\n"
                "      return FAILED(shutdown_hr) ? shutdown_hr\n"
                "                                 : Configure(activation, encoder_device.Get(), configure_buffer, tuning);\n"
                "    };\n"
                "    HRESULT hr = Configure(activation, encoder_device.Get(), !use_driver_buffer_,\n"
                "                           &applied_tuning, &applied_reference_limit);\n"
                "    if (FAILED(hr) && applied_reference_limit) {\n"
                "      // A driver can accept the limit but reject the stream. Keep the\n"
                "      // balanced quality/speed preset on the retry with driver defaults.\n"
                "      applied_tuning = false;\n"
                "      hr = retry(!use_driver_buffer_, &applied_tuning);\n"
                "    }\n"
                "    if (FAILED(hr) && applied_tuning) hr = retry(!use_driver_buffer_);",
                "    bool applied_tuning = false;\n"
                "    bool applied_reference_limit = false;\n"
                "    bool applied_amd_hevc_vbr = false;\n"
                "    bool allow_vbr = true;\n"
                "    const auto retry = [&](bool configure_buffer, bool* tuning = nullptr) {\n"
                "      Reset();\n"
                "      const HRESULT shutdown_hr = activation->ShutdownObject();\n"
                "      return FAILED(shutdown_hr)\n"
                "                 ? shutdown_hr\n"
                "                 : Configure(activation, encoder_device.Get(), configure_buffer,\n"
                "                             tuning, nullptr, allow_vbr, &applied_amd_hevc_vbr);\n"
                "    };\n"
                "    HRESULT hr = Configure(activation, encoder_device.Get(), !use_driver_buffer_,\n"
                "                           &applied_tuning, &applied_reference_limit,\n"
                "                           allow_vbr, &applied_amd_hevc_vbr);\n"
                "    if (FAILED(hr) && applied_amd_hevc_vbr) {\n"
                "      LOG_WARN(\"AMD HEVC PeakConstrainedVBR stream init failed (0x{:08x}); \"\n"
                "               \"retrying with CBR\",\n"
                "               static_cast<uint32_t>(hr));\n"
                "      allow_vbr = false;\n"
                "      applied_amd_hevc_vbr = false;\n"
                "      applied_tuning = false;\n"
                "      hr = retry(!use_driver_buffer_, &applied_tuning);\n"
                "    }\n"
                "    if (FAILED(hr) && applied_reference_limit) {\n"
                "      // A driver can accept the limit but reject the stream. Keep the\n"
                "      // balanced quality/speed preset on the retry with driver defaults.\n"
                "      applied_tuning = false;\n"
                "      hr = retry(!use_driver_buffer_, &applied_tuning);\n"
                "    }\n"
                "    if (FAILED(hr) && applied_tuning) hr = retry(!use_driver_buffer_);",
            ),
            (
                "    if (geometry_changed || reconfigure_ || (reopen_for_bitrate && !preparing)) {\n"
                "      config_.init_width = static_cast<int>(raw.Width());\n"
                "      config_.init_height = static_cast<int>(raw.Height());\n"
                "      HRESULT hr = Initialize();",
                "    if (geometry_changed || reconfigure_ || (reopen_for_bitrate && !preparing)) {\n"
                "      const char* rebuild_reason =\n"
                "          geometry_changed ? \"geometry_changed\"\n"
                "          : reconfigure_   ? \"reconfigure\"\n"
                "                           : \"reopen_for_bitrate\";\n"
                "      LOG_INFO(\"WMF encoder rebuild: codec={} {}x{} -> {}x{} bitrate={} fps={}->{} reason={}\",\n"
                "               CodecName(), config_.init_width, config_.init_height,\n"
                "               raw.Width(), raw.Height(), config_.init_bitrate,\n"
                "               streaming_fps_, config_.max_frame_rate, rebuild_reason);\n"
                "      config_.init_width = static_cast<int>(raw.Width());\n"
                "      config_.init_height = static_cast<int>(raw.Height());\n"
                "      HRESULT hr = Initialize();",
            ),
            (
                "  bool use_driver_buffer_ = false;",
                "  bool use_driver_buffer_ = false;\n"
                "  bool is_amd_encoder_ = false;",
            ),
            (
                "    if (!impl_->encoder_) return -1;\n"
                "    if (impl_->config_.max_frame_rate != frame_rate) impl_->reconfigure_ = true;\n"
                "    impl_->config_.max_frame_rate = frame_rate;\n"
                "    impl_->input_frame_rate_ = frame_rate;\n"
                "    return 0;",
                "    if (!impl_->encoder_) return -1;\n"
                "    const int prev_fps = impl_->config_.max_frame_rate;\n"
                "    impl_->config_.max_frame_rate = frame_rate;\n"
                "    impl_->input_frame_rate_ = frame_rate;\n"
                "    const bool is_amd_hevc =\n"
                "        impl_->codec_ == VideoCodecType::H265 &&\n"
                "        (impl_->is_amd_encoder_ || impl_->capture_vendor_ == kAmdAdapterVendorId);\n"
                "    if (prev_fps != frame_rate &&\n"
                "        (!is_amd_hevc || frame_rate > impl_->streaming_fps_)) {\n"
                "      impl_->reconfigure_ = true;\n"
                "    }\n"
                "    return 0;",
            ),
        ],
    )

    # 3. src/qos/web/web_qos_controller.h & .cpp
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
                "  explicit WebQosController(int64_t now_ms, int max_network_bps = kDefaultMaxNetworkBitrateBps);",
                "  struct Diagnostics {\n"
                "    int min_rtt_ms = 0;\n"
                "    int probe_floor_bps = 0;\n"
                "    int acknowledged_bps = 0;\n"
                "    int max_video_bps = 0;\n"
                "    int last_received_bps = 0;\n"
                "    int last_sent_bps = 0;\n"
                "    int64_t healthy_ms = 0;\n"
                "    int64_t decode_progress_age_ms = -1;\n"
                "    bool application_limited = false;\n"
                "  };\n\n"
                "  explicit WebQosController(int64_t now_ms, int max_network_bps = kDefaultMaxNetworkBitrateBps);",
            ),
            (
                "  Budget Update(int64_t now_ms, int queue_ms, bool pacing_keyframe = false);",
                "  void SetMaxVideoBitrate(int max_video_bps, int64_t now_ms);\n"
                "  Budget Update(int64_t now_ms, int queue_ms, bool pacing_keyframe = false);\n"
                "  Diagnostics GetDiagnostics(int64_t now_ms) const;",
            ),
            (
                "  void ResetProbe();",
                "  void ResetProbe();\n"
                "  void SoftenProbe(double loss_ratio, int64_t now_ms);",
            ),
            (
                "  int acknowledged_bps_ = 0;\n"
                "  int64_t last_received_rate_ms_ = -1;",
                "  int acknowledged_bps_ = 0;\n"
                "  int64_t last_received_rate_ms_ = -1;\n"
                "  int last_received_bps_ = 0;\n"
                "  int last_sent_bps_ = 0;\n"
                "  int max_video_bps_ = 0;\n"
                "  int64_t last_probe_soften_ms_ = -1;",
            ),
        ],
    )

    patch_file(
        root / "src/qos/web/web_qos_controller.cpp",
        [
            (
                "#include \"bitrate_limits.h\"",
                "#include \"bitrate_limits.h\"\n#include \"log.h\"",
            ),
            (
                "void WebQosController::Start(int64_t now_ms) {\n"
                "  // Signaling/ICE setup is not a period of missing media feedback.\n"
                "  started_ms_ = last_feedback_ms_ = last_update_ms_ = now_ms;\n"
                "  send_window_ms_ = now_ms;\n"
                "  sent_bytes_ = 0;\n"
                "  application_limited_ = false;\n"
                "}",
                "void WebQosController::Start(int64_t now_ms) {\n"
                "  // Signaling/ICE setup is not a period of missing media feedback.\n"
                "  started_ms_ = last_feedback_ms_ = last_update_ms_ = now_ms;\n"
                "  send_window_ms_ = now_ms;\n"
                "  sent_bytes_ = 0;\n"
                "  application_limited_ = false;\n"
                "  LOG_INFO(\"Web QoS start: init_net={} init_video={} max_net={} user_cap={}\",\n"
                "           budget_.network_bps, budget_.video_bps, max_network_bps_, max_video_bps_);\n"
                "}",
            ),
            (
                "  } else if (budget_.receiver_bps > 0 &&\n"
                "             bitrate_bps < budget_.receiver_bps * 0.8) {\n"
                "    healthy_since_ms_ = -1;\n"
                "    probe_floor_bps_ = 0;\n"
                "  }",
                "  } else if (budget_.receiver_bps > 0 &&\n"
                "             bitrate_bps < budget_.receiver_bps * 0.8) {\n"
                "    healthy_since_ms_ = -1;\n"
                "    if (probe_floor_bps_ > 0) {\n"
                "      probe_floor_bps_ = std::max(\n"
                "          bitrate_bps,\n"
                "          static_cast<int>(std::min(probe_floor_bps_, budget_.network_bps) * 0.85));\n"
                "    }\n"
                "  }",
            ),
            (
                "    if (budget_.loss_ratio > 0.02) {\n"
                "      ResetProbe();\n"
                "      last_loss_ms_ = now_ms;\n"
                "    }",
                "    if (budget_.loss_ratio > 0.02) {\n"
                "      const bool sparse_blip =\n"
                "          lost > 0 && lost <= 2 && expected < 16 &&\n"
                "          (last_loss_ms_ < 0 || now_ms - last_loss_ms_ >= 2000);\n"
                "      if (!sparse_blip) {\n"
                "        SoftenProbe(budget_.loss_ratio, now_ms);\n"
                "      }\n"
                "      last_loss_ms_ = now_ms;\n"
                "    }",
            ),
            (
                "void WebQosController::ResetProbe() {\n"
                "  healthy_since_ms_ = -1;\n"
                "  probe_floor_bps_ = 0;\n"
                "  acknowledged_bps_ = 0;\n"
                "}\n\n"
                "void WebQosController::BackOff(double factor, int64_t now_ms) {\n"
                "  ResetProbe();\n"
                "  if (last_backoff_ms_ >= 0 && now_ms - last_backoff_ms_ < 1000) return;\n"
                "  last_backoff_ms_ = now_ms;\n"
                "  estimator_.SetSendBitrate(\n"
                "      DataRate::BitsPerSec(std::max(\n"
                "          kMinNetworkBps, static_cast<int>(budget_.network_bps * factor))),\n"
                "      Timestamp::Millis(now_ms));\n"
                "  budget_.network_bps =\n"
                "      std::min(budget_.network_bps, estimator_.target_rate().bps<int>());\n"
                "}",
                "void WebQosController::ResetProbe() {\n"
                "  healthy_since_ms_ = -1;\n"
                "  probe_floor_bps_ = 0;\n"
                "  acknowledged_bps_ = 0;\n"
                "}\n\n"
                "void WebQosController::SoftenProbe(double loss_ratio, int64_t now_ms) {\n"
                "  healthy_since_ms_ = -1;\n"
                "  if (last_probe_soften_ms_ >= 0 && now_ms - last_probe_soften_ms_ < 500) {\n"
                "    return;\n"
                "  }\n"
                "  last_probe_soften_ms_ = now_ms;\n"
                "  const double factor = loss_ratio > 0.20   ? 0.70\n"
                "                        : loss_ratio > 0.08 ? 0.80\n"
                "                                            : 0.88;\n"
                "  const int basis = probe_floor_bps_ > 0\n"
                "      ? std::min(probe_floor_bps_, budget_.network_bps)\n"
                "      : budget_.network_bps;\n"
                "  if (basis > 0) {\n"
                "    probe_floor_bps_ =\n"
                "        std::max(kMinNetworkBps, static_cast<int>(basis * factor));\n"
                "  }\n"
                "  if (acknowledged_bps_ > 0) {\n"
                "    acknowledged_bps_ = static_cast<int>(acknowledged_bps_ * 0.85);\n"
                "  }\n"
                "}\n\n"
                "void WebQosController::BackOff(double factor, int64_t now_ms) {\n"
                "  healthy_since_ms_ = -1;\n"
                "  if (last_backoff_ms_ >= 0 && now_ms - last_backoff_ms_ < 1000) return;\n"
                "  last_backoff_ms_ = now_ms;\n"
                "  const int backed_off = std::max(\n"
                "      kMinNetworkBps, static_cast<int>(budget_.network_bps * factor));\n"
                "  probe_floor_bps_ =\n"
                "      probe_floor_bps_ > 0 ? std::min(probe_floor_bps_, backed_off) : backed_off;\n"
                "  acknowledged_bps_ = std::min(acknowledged_bps_, backed_off);\n"
                "  estimator_.SetSendBitrate(\n"
                "      DataRate::BitsPerSec(backed_off),\n"
                "      Timestamp::Millis(now_ms));\n"
                "  budget_.network_bps =\n"
                "      std::min(budget_.network_bps, estimator_.target_rate().bps<int>());\n"
                "}",
            ),
            (
                "  // Even when RR owns loss estimation, fresh browser loss must stop a probe.\n"
                "  if (expected > 0 && lost > expected * 0.02) {\n"
                "    ResetProbe();\n"
                "    last_loss_ms_ = now_ms;\n"
                "  }",
                "  last_received_bps_ = received_bps;\n"
                "  // Even when RR owns loss estimation, fresh browser loss must stop a probe.\n"
                "  if (expected > 0 && lost > expected * 0.02) {\n"
                "    const bool sparse_blip =\n"
                "        lost > 0 && lost <= 2 && expected < 16 &&\n"
                "        (last_loss_ms_ < 0 || now_ms - last_loss_ms_ >= 2000);\n"
                "    if (!sparse_blip) {\n"
                "      SoftenProbe(static_cast<double>(lost) / expected, now_ms);\n"
                "    }\n"
                "    last_loss_ms_ = now_ms;\n"
                "  }",
            ),
            (
                "  if (budget_.feedback_age_ms > 1500 || budget_.loss_ratio > 0.02)\n"
                "    probe_floor_bps_ = 0;\n"
                "  if (can_probe && (last_probe_ms_ < 0 || now_ms - last_probe_ms_ >= 1000)) {\n"
                "    probe_floor_bps_ = static_cast<int>(budget_.network_bps * 1.08) + 8000;\n"
                "    last_probe_ms_ = now_ms;\n"
                "  }",
                "  if (budget_.feedback_age_ms > 5000)\n"
                "    probe_floor_bps_ = 0;\n"
                "  if (can_probe && (last_probe_ms_ < 0 || now_ms - last_probe_ms_ >= 1000)) {\n"
                "    probe_floor_bps_ = static_cast<int>(budget_.network_bps * 1.15) + 64000;\n"
                "    last_probe_ms_ = now_ms;\n"
                "  }",
            ),
            (
                "WebQosController::Budget WebQosController::Update(int64_t now_ms,",
                "void WebQosController::SetMaxVideoBitrate(int max_video_bps, int64_t now_ms) {\n"
                "  max_video_bps_ = max_video_bps > 0\n"
                "      ? std::clamp(max_video_bps, 500000, 50000000)\n"
                "      : 0;\n"
                "  const int max_net_bps = max_video_bps_ > 0\n"
                "      ? std::clamp(static_cast<int>(max_video_bps_ / 0.85) + 96000,\n"
                "                   kMinNetworkBps, max_network_bps_)\n"
                "      : max_network_bps_;\n"
                "  const int target_net_bps = max_video_bps_ > 0\n"
                "      ? std::min(budget_.network_bps, max_net_bps)\n"
                "      : std::min(max_net_bps, std::max(budget_.network_bps, kInitialNetworkBps));\n"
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
                "    const auto sent_bps = sent_bytes_ * 8000 / (now_ms - send_window_ms_);\n"
                "    application_limited_ = sent_bps < budget_.network_bps * 0.65 && queue_ms < 50;",
                "    const auto sent_bps = sent_bytes_ * 8000 / (now_ms - send_window_ms_);\n"
                "    last_sent_bps_ = static_cast<int>(std::min<uint64_t>(sent_bps, 200000000ULL));\n"
                "    application_limited_ = sent_bps < budget_.network_bps * 0.65 && queue_ms < 50;",
            ),
            (
                "  const int increase =\n"
                "      static_cast<int>((budget_.network_bps * 0.15 + 10000) * seconds);\n"
                "  budget_.network_bps =\n"
                "      std::clamp(std::min(desired, budget_.network_bps + increase),\n"
                "                 kMinNetworkBps, max_network_bps_);",
                "  const int increase =\n"
                "      static_cast<int>((budget_.network_bps * 0.40 + 250000) * seconds);\n"
                "  const int effective_max_net_bps = max_video_bps_ > 0\n"
                "      ? std::clamp(static_cast<int>(max_video_bps_ / 0.85) + 96000,\n"
                "                   kMinNetworkBps, max_network_bps_)\n"
                "      : max_network_bps_;\n"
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
            (
                "  last_update_ms_ = now_ms;\n"
                "  return budget_;\n"
                "}",
                "  last_update_ms_ = now_ms;\n"
                "  return budget_;\n"
                "}\n\n"
                "WebQosController::Diagnostics WebQosController::GetDiagnostics(\n"
                "    int64_t now_ms) const {\n"
                "  Diagnostics d;\n"
                "  d.min_rtt_ms = min_rtt_ms_;\n"
                "  d.probe_floor_bps = probe_floor_bps_;\n"
                "  d.acknowledged_bps = acknowledged_bps_;\n"
                "  d.max_video_bps = max_video_bps_;\n"
                "  d.last_received_bps = last_received_bps_;\n"
                "  d.last_sent_bps = last_sent_bps_;\n"
                "  d.healthy_ms = healthy_since_ms_ >= 0 ? now_ms - healthy_since_ms_ : 0;\n"
                "  d.decode_progress_age_ms =\n"
                "      last_decode_progress_ms_ >= 0 ? now_ms - last_decode_progress_ms_ : -1;\n"
                "  d.application_limited = application_limited_;\n"
                "  return d;\n"
                "}",
            ),
        ],
    )

    # 4. src/qos/web/web_media_handler.h & .cpp
    patch_file(
        root / "src/qos/web/web_media_handler.h",
        [
            (
                "  void SetFrameDeadline(int deadline_ms);",
                "  void SetFrameDeadline(int deadline_ms);\n"
                "  void SetMaxVideoBitrate(int max_video_bps);",
            ),
            (
                "    int64_t last_recovery_ms = -1;\n"
                "    std::map<uint32_t, int64_t> sender_reports;",
                "    int64_t last_recovery_ms = -1;\n"
                "    int64_t last_rr_log_ms = -1;\n"
                "    int last_rr_rtt_ms = 0;\n"
                "    std::map<uint32_t, int64_t> sender_reports;",
            ),
            (
                "  double audio_tokens_ = 0;\n"
                "  std::thread worker_;",
                "  double audio_tokens_ = 0;\n"
                "  int64_t last_remb_log_ms_ = -1;\n"
                "  int last_logged_remb_bps_ = 0;\n"
                "  std::thread worker_;",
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
            (
                "  if (accept && (bytes > kMaxQueuedBytes - queued_bytes_ || delta_too_late)) {\n"
                "    if (it->second.last_recovery_ms < 0 ||\n"
                "        now - it->second.last_recovery_ms >= 1000)\n"
                "      LOG_DEBUG(\"Web frame rejected: ssrc={} keyframe={} bytes={} queued={} \"\n"
                "                \"network={}\",\n"
                "                ssrc, keyframe, bytes, queued_bytes_, budget_.network_bps);\n"
                "    RecoverLocked(ssrc, now, true, keyframe);\n"
                "    accept = false;\n"
                "  }\n"
                "  if (accept && keyframe) {\n"
                "    it->second.waiting_for_keyframe = it->second.request_keyframe = false;\n"
                "    it->second.blocked_keyframes = 0;\n"
                "    // A complete recovery frame fits again. Keeping a historic pacer penalty\n"
                "    // would lower FPS and inflate per-frame encoder budgets indefinitely.\n"
                "    it->second.recovery_scale = 1;\n"
                "  }",
                "  const bool over_max_queue = bytes > kMaxQueuedBytes - queued_bytes_;\n"
                "  if (accept && (over_max_queue || delta_too_late)) {\n"
                "    const char* reject_reason = over_max_queue ? \"max_queue_bytes\" : \"delta_deadline\";\n"
                "    const bool should_log = keyframe || it->second.last_recovery_ms < 0 ||\n"
                "                            now - it->second.last_recovery_ms >= 1000;\n"
                "    const size_t prev_queued = queued_bytes_;\n"
                "    RecoverLocked(ssrc, now, true, keyframe);\n"
                "    if (should_log) {\n"
                "      LOG_INFO(\"Web frame rejected: ssrc={} keyframe={} reason={} bytes={} \"\n"
                "               \"queued_bytes={} net={} video={} blocked_kf={} \"\n"
                "               \"rec_scale={:.3f} kf_scale={:.3f}\",\n"
                "               ssrc, keyframe, reject_reason, bytes, prev_queued,\n"
                "               budget_.network_bps, budget_.video_bps,\n"
                "               it->second.blocked_keyframes, it->second.recovery_scale,\n"
                "               it->second.keyframe_scale);\n"
                "    }\n"
                "    accept = false;\n"
                "  }\n"
                "  if (accept && keyframe) {\n"
                "    const bool was_recovering =\n"
                "        it->second.waiting_for_keyframe || it->second.blocked_keyframes > 0;\n"
                "    const int prev_blocked = it->second.blocked_keyframes;\n"
                "    it->second.waiting_for_keyframe = it->second.request_keyframe = false;\n"
                "    it->second.blocked_keyframes = 0;\n"
                "    // A complete recovery frame fits again. Keeping a historic pacer penalty\n"
                "    // would lower FPS and inflate per-frame encoder budgets indefinitely.\n"
                "    it->second.recovery_scale = 1;\n"
                "    if (was_recovering) {\n"
                "      LOG_INFO(\"Web keyframe accepted: ssrc={} bytes={} prev_blocked_kf={} \"\n"
                "               \"net={} video={} kf_scale={:.3f}\",\n"
                "               ssrc, bytes, prev_blocked, budget_.network_bps,\n"
                "               budget_.video_bps, it->second.keyframe_scale);\n"
                "    }\n"
                "  }",
            ),
            (
                "        if (stream.has_report && expected > 0 && expected <= 1000000)\n"
                "          qos_.OnReceiverReport(int64_t(lost) - stream.reported_loss, expected,\n"
                "                                rtt_ms, now_ms);\n"
                "        else if (!stream.has_report || rtt_ms > 0)\n"
                "          qos_.OnReceiverReport(0, 0, rtt_ms, now_ms);",
                "        const int64_t delta_lost =\n"
                "            stream.has_report ? (int64_t(lost) - stream.reported_loss) : 0;\n"
                "        if (stream.has_report && expected > 0 && expected <= 1000000)\n"
                "          qos_.OnReceiverReport(delta_lost, expected, rtt_ms, now_ms);\n"
                "        else if (!stream.has_report || rtt_ms > 0)\n"
                "          qos_.OnReceiverReport(0, 0, rtt_ms, now_ms);\n"
                "        const bool rr_alert =\n"
                "            (expected > 0 && delta_lost > expected * 0.02) ||\n"
                "            (rtt_ms > 0 && stream.last_rr_rtt_ms > 0 &&\n"
                "             rtt_ms > stream.last_rr_rtt_ms + 40);\n"
                "        if (rr_alert || stream.last_rr_log_ms < 0 ||\n"
                "            now_ms - stream.last_rr_log_ms >= 5000) {\n"
                "          LOG_INFO(\"Web RTCP RR: ssrc={} lost={} expected={} rtt_ms={} \"\n"
                "                   \"net={} video={}\",\n"
                "                   Read32(block), delta_lost, expected, rtt_ms,\n"
                "                   budget_.network_bps, budget_.video_bps);\n"
                "          stream.last_rr_log_ms = now_ms;\n"
                "          if (rtt_ms > 0) stream.last_rr_rtt_ms = rtt_ms;\n"
                "        }",
            ),
            (
                "          qos_.OnReceiverEstimate(\n"
                "              static_cast<int>(std::min<uint64_t>(rate, INT32_MAX)), now_ms);",
                "          const int remb_bps =\n"
                "              static_cast<int>(std::min<uint64_t>(rate, INT32_MAX));\n"
                "          qos_.OnReceiverEstimate(remb_bps, now_ms);\n"
                "          const bool remb_shift =\n"
                "              last_logged_remb_bps_ <= 0 ||\n"
                "              remb_bps < last_logged_remb_bps_ * 0.8 ||\n"
                "              remb_bps > last_logged_remb_bps_ * 1.25;\n"
                "          if ((remb_shift && (last_remb_log_ms_ < 0 || now_ms - last_remb_log_ms_ >= 1000)) ||\n"
                "              last_remb_log_ms_ < 0 || now_ms - last_remb_log_ms_ >= 5000) {\n"
                "            LOG_INFO(\"Web RTCP REMB: remb_bps={} prev_remb={} net={} video={}\",\n"
                "                     remb_bps, last_logged_remb_bps_, budget_.network_bps,\n"
                "                     budget_.video_bps);\n"
                "            last_remb_log_ms_ = now_ms;\n"
                "            last_logged_remb_bps_ = remb_bps;\n"
                "          }",
            ),
            (
                "        state.keyframe_scale = std::min(1.0, state.keyframe_scale * 2);\n"
                "        state.last_keyframe_failure_ms = now;",
                "        state.keyframe_scale = std::min(1.0, state.keyframe_scale * 2);\n"
                "        state.last_keyframe_failure_ms = now;\n"
                "        LOG_INFO(\"Web keyframe_scale recovered: ssrc={} kf_scale={:.3f} \"\n"
                "                 \"net={} fail_bps={}\",\n"
                "                 ssrc, state.keyframe_scale, budget_.network_bps,\n"
                "                 state.keyframe_failure_bps);",
            ),
            (
                "    if (now - last_log >= 5000 && !streams_.empty()) {\n"
                "      LOG_DEBUG(\n"
                "          \"Web QoS: network={} video={} fps={} queue_ms={} loss={} rtt={} \"\n"
                "          \"receiver={} \"\n"
                "          \"feedback_age={}\",\n"
                "          budget_.network_bps, budget_.video_bps, budget_.max_fps, delay,\n"
                "          budget_.loss_ratio, budget_.rtt_ms, budget_.receiver_bps,\n"
                "          budget_.feedback_age_ms);\n"
                "      last_log = now;\n"
                "    }",
                "    if (now - last_log >= 5000 && !streams_.empty() && media_started_) {\n"
                "      const auto d = qos_.GetDiagnostics(now);\n"
                "      LOG_INFO(\n"
                "          \"Web QoS: net={} video={} user_cap={} sent_bps={} recv_bps={} \"\n"
                "          \"remb={} probe_floor={} ack={} fps={} queue_ms={} queued_bytes={} \"\n"
                "          \"loss={:.3f} rtt={} min_rtt={} fb_age={} healthy_ms={} \"\n"
                "          \"dec_age={} dec_scale={:.3f} app_lim={} pacing_kf={}\",\n"
                "          budget_.network_bps, budget_.video_bps, d.max_video_bps,\n"
                "          d.last_sent_bps, d.last_received_bps, budget_.receiver_bps,\n"
                "          d.probe_floor_bps, d.acknowledged_bps, budget_.max_fps, delay,\n"
                "          queued_bytes_, budget_.loss_ratio, budget_.rtt_ms, d.min_rtt_ms,\n"
                "          budget_.feedback_age_ms, d.healthy_ms, d.decode_progress_age_ms,\n"
                "          budget_.decode_scale, d.application_limited, pacing_keyframe);\n"
                "      last_log = now;\n"
                "    }",
            ),
        ],
    )

    # 5. src/transport/datachannel_transport.h & .cpp
    patch_file(
        root / "src/transport/datachannel_transport.h",
        [
            (
                "  int64_t source_started_ms_ = -1;\n"
                "  int64_t downscale_since_ms_ = -1;",
                "  int64_t source_started_ms_ = -1;\n"
                "  int64_t downscale_since_ms_ = -1;\n"
                "  uint64_t encoded_bytes_window_ = 0;\n"
                "  int64_t encoded_window_ms_ = -1;\n"
                "  int last_encoded_bps_ = 0;\n"
                "  int64_t last_stream_diag_ms_ = -1;",
            ),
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
                "          LOG_INFO(\n"
                "              \"Web negotiated video settings: quality={} fps={} preference={}\",\n"
                "              static_cast<int>(quality), frame_rate,\n"
                "              static_cast<int>(preference));",
                "          LOG_INFO(\n"
                "              \"Web negotiated video settings: quality={} fps={} preference={} \"\n"
                "              \"rebuilt_encoder={}\",\n"
                "              static_cast<int>(quality), frame_rate,\n"
                "              static_cast<int>(preference), reconfigure_codec);",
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
            (
                "    budget.video_bps = std::min(budget.video_bps,\n"
                "        self->resolution_adapter_->MaxMediaBitrate(encode_width, encode_height));",
                "    budget.video_bps = std::min(budget.video_bps,\n"
                "        self->resolution_adapter_->MaxMediaBitrate(encode_width, encode_height));\n"
                "    if (const int user_cap = self->user_max_bitrate_bps_.load(); user_cap > 0) {\n"
                "      budget.video_bps = std::min(budget.video_bps, user_cap);\n"
                "    }",
            ),
            (
                "    const int encoded = codec->Encode(\n"
                "        std::move(raw_frame),\n"
                "        [weak_self, track_shared,\n"
                "         stream_id](const EncodedFrame& encoded_frame) -> int {\n"
                "          auto self_track = weak_self.lock();\n"
                "          if (!self_track) return -1;\n\n"
                "          if (!track_shared || !track_shared->isOpen()) {\n"
                "            LOG_WARN(\"[{}] Track closed, drop encoded frame size {}\", stream_id,\n"
                "                     encoded_frame.Size());\n"
                "            return -1;\n"
                "          }\n\n"
                "          try {\n"
                "            track_shared->sendFrame(\n"
                "                reinterpret_cast<const std::byte*>(encoded_frame.Buffer()),\n"
                "                encoded_frame.Size(),\n"
                "                std::chrono::duration<double, std::micro>(\n"
                "                    encoded_frame.CapturedTimestamp()));\n"
                "          } catch (const std::exception& error) {\n"
                "            self_track->RequestVideoKeyFrame(stream_id);\n"
                "            LOG_WARN(\"Web video send failed: {}\", error.what());\n"
                "            return -1;\n"
                "          }\n"
                "          return 0;\n"
                "        });",
                "    const int encoded = codec->Encode(\n"
                "        std::move(raw_frame),\n"
                "        [weak_self, track_shared, stream,\n"
                "         stream_id](const EncodedFrame& encoded_frame) -> int {\n"
                "          auto self_track = weak_self.lock();\n"
                "          if (!self_track) return -1;\n\n"
                "          if (!track_shared || !track_shared->isOpen()) {\n"
                "            LOG_WARN(\"[{}] Track closed, drop encoded frame size {}\", stream_id,\n"
                "                     encoded_frame.Size());\n"
                "            return -1;\n"
                "          }\n\n"
                "          const int64_t enc_now = self_track->clock_->CurrentTimeMs();\n"
                "          if (stream->encoded_window_ms_ < 0) {\n"
                "            stream->encoded_window_ms_ = enc_now;\n"
                "          }\n"
                "          stream->encoded_bytes_window_ += encoded_frame.Size();\n"
                "          if (enc_now - stream->encoded_window_ms_ >= 1000) {\n"
                "            const int64_t dt = std::max<int64_t>(1, enc_now - stream->encoded_window_ms_);\n"
                "            stream->last_encoded_bps_ = static_cast<int>(\n"
                "                std::min<uint64_t>(stream->encoded_bytes_window_ * 8000 / dt, 200000000ULL));\n"
                "            stream->encoded_bytes_window_ = 0;\n"
                "            stream->encoded_window_ms_ = enc_now;\n"
                "          }\n\n"
                "          try {\n"
                "            track_shared->sendFrame(\n"
                "                reinterpret_cast<const std::byte*>(encoded_frame.Buffer()),\n"
                "                encoded_frame.Size(),\n"
                "                std::chrono::duration<double, std::micro>(\n"
                "                    encoded_frame.CapturedTimestamp()));\n"
                "          } catch (const std::exception& error) {\n"
                "            self_track->RequestVideoKeyFrame(stream_id);\n"
                "            LOG_WARN(\"Web video send failed: {}\", error.what());\n"
                "            return -1;\n"
                "          }\n"
                "          return 0;\n"
                "        });\n"
                "    if (stream->last_stream_diag_ms_ < 0 ||\n"
                "        now_ms - stream->last_stream_diag_ms_ >= 5000) {\n"
                "      stream->last_stream_diag_ms_ = now_ms;\n"
                "      LOG_INFO(\"Web stream diag: stream={} ssrc={} res={}x{} src={}x{} \"\n"
                "               \"target_bps={} applied_bps={} encoded_bps={} user_cap={} \"\n"
                "               \"fps={} dec_scale={:.3f} kf_scale={:.3f}\",\n"
                "               stream_id, stream->ssrc_, stream->adapted_width_,\n"
                "               stream->adapted_height_, stream->source_width_,\n"
                "               stream->source_height_, budget.video_bps,\n"
                "               stream->applied_bitrate_, stream->last_encoded_bps_,\n"
                "               self->user_max_bitrate_bps_.load(), effective_fps,\n"
                "               budget.decode_scale, budget.keyframe_scale);\n"
                "    }",
            ),
            (
                "      LOG_DEBUG(\n"
                "          \"Web receiver: peer={} fps={} size={}x{} jitter_ms={} decode_ms={} \"\n"
                "          \"frozen={} packets={} lost={} ice_local={} ice_remote={} \"\n"
                "          \"browser_relay_protocol={}\",\n"
                "          remote_id_, fps, report.value(\"width\", 0), report.value(\"height\", 0),\n"
                "          jitter_ms, decode_ms, frozen, expected, lost, local_route.str(),\n"
                "          remote_route.str(), relay_protocol);",
                "      LOG_INFO(\n"
                "          \"Web receiver: fps={:.1f} size={}x{} recv_bps={} rtt_ms={} \"\n"
                "          \"jitter_ms={:.1f} decode_ms={:.1f} frozen={} packets={} lost={} \"\n"
                "          \"ice_local={} ice_remote={} browser_relay_protocol={}\",\n"
                "          fps, report.value(\"width\", 0), report.value(\"height\", 0),\n"
                "          report.value(\"received_bps\", 0), rtt_ms,\n"
                "          jitter_ms, decode_ms, frozen, expected, lost, local_route.str(),\n"
                "          remote_route.str(), relay_protocol);",
            ),
        ],
    )

    # 6. src/pc/datachannel_connection.h & .cpp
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

    print("All v1.7.13-4 MiniRTC patches applied cleanly!")


if __name__ == "__main__":
    main()
