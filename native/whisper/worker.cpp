// Persistent, CPU-only local Whisper worker. Input: little-endian uint32
// PCM sample count followed by signed 16-bit mono PCM at 16 kHz.
// Output: READY, TEXT:<hex UTF-8>, or ERROR:<fixed code>, one line each.
#include "whisper.h"
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <memory>
#include <string>
#include <vector>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static void hex_line(const std::string & text) {
    static const char digits[] = "0123456789abcdef";
    std::cout << "TEXT:";
    for (unsigned char c : text) {
        std::cout << digits[c >> 4] << digits[c & 15];
    }
    std::cout << std::endl;
}

int main(int argc, char ** argv) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
#endif
    if (argc != 3) return 2;
    const int threads = std::max(1, std::min(4, std::atoi(argv[2])));
    auto cp = whisper_context_default_params();
    cp.use_gpu = false;
    std::unique_ptr<whisper_context, decltype(&whisper_free)> ctx(
        whisper_init_from_file_with_params(argv[1], cp), whisper_free);
    if (!ctx) {
        std::cout << "ERROR:model" << std::endl;
        return 3;
    }
    std::cout << "READY" << std::endl;
    while (true) {
        unsigned char size[4];
        if (!std::cin.read(reinterpret_cast<char *>(size), 4)) break;
        const uint32_t n = uint32_t(size[0]) | (uint32_t(size[1]) << 8) |
            (uint32_t(size[2]) << 16) | (uint32_t(size[3]) << 24);
        if (n == 0) break;
        if (n > 16000u * 20u || n < 1600u) {
            std::cout << "ERROR:frame" << std::endl;
            return 4;
        }
        std::vector<unsigned char> raw(size_t(n) * 2);
        if (!std::cin.read(reinterpret_cast<char *>(raw.data()), raw.size())) return 5;
        std::vector<float> samples(n);
        for (uint32_t i = 0; i < n; ++i) {
            const uint16_t u = uint16_t(raw[2*i]) | (uint16_t(raw[2*i+1]) << 8);
            const int32_t v = u >= 32768u ? int32_t(u) - 65536 : int32_t(u);
            samples[i] = float(v) / 32768.0f;
        }
        auto p = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
        p.n_threads = threads;
        p.language = "en";
        p.translate = false;
        p.no_context = true;
        p.print_progress = false;
        p.print_realtime = false;
        p.print_timestamps = false;
        p.print_special = false;
        p.no_timestamps = true;
        p.suppress_blank = true;
        p.suppress_nst = true;
        if (whisper_full(ctx.get(), p, samples.data(), int(n)) != 0) {
            std::cout << "ERROR:decode" << std::endl;
            return 6;
        }
        std::string text;
        for (int i = 0; i < whisper_full_n_segments(ctx.get()); ++i) {
            if (whisper_full_get_segment_no_speech_prob(ctx.get(), i) > 0.7f) continue;
            text += whisper_full_get_segment_text(ctx.get(), i);
        }
        hex_line(text);
    }
    return 0;
}
