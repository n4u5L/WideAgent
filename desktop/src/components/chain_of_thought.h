#pragma once

#include <cstddef>
#include <string>
#include <vector>

#include <huxerui/resource.h>
#include <huxerui/view.h>

namespace wideharness {

enum class ChainOfThoughtStyle { Card, Text };

struct StepImage {
  huxerui::ImageVariant image;
  std::string description;
};

/// 展示层只接收可见的步骤摘要、详情和配图，数据来源由调用方决定。
struct ThinkingStepView {
  std::string id;
  std::string title;
  std::string tool_name;
  std::string hint;
  std::string details;
  int duration_ms = 0;
  std::string meta;
  std::vector<StepImage> images;
};

/// 收起时卡片只显示最后 preview_limit 步，文本模式只保留摘要。
huxerui::View ChainOfThought(
    const std::vector<ThinkingStepView>& steps,
    bool loading = false,
    ChainOfThoughtStyle style = ChainOfThoughtStyle::Card,
    std::size_t preview_limit = 2
);

} // namespace wideharness
