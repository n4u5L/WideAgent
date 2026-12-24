#include <huxerui/huxerui.h>

namespace wideharness {
huxerui::View ChainOfThoughtPreview();
}

huxerui::View App() {
  return wideharness::ChainOfThoughtPreview();
}

const huxerui::Application application{
    App,
    {
        .window = {
            .title = "WideHarness · 思考过程预览",
            .initial_size = {920.0F, 760.0F},
            .minimum_size = huxerui::Size{340.0F, 320.0F},
        },
        .show_debug_overlay = false,
    }
};

int main() {
  return huxerui::RunApplication();
}
