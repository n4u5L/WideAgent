#include "animate_content_size.h"

#include <algorithm>
#include <variant>

#include <huxerui/huxerui.h>

namespace wideharness {
namespace {
using namespace huxerui;

struct SizeSpec {
  using Value = AnimationSpec;
};

struct ContentMotion {
  explicit ContentMotion(Size initial) : width(initial.width), height(initial.height), target(initial) {}

  MotionController width;
  MotionController height;
  Size target;

  Size Current() const {
    return {std::max(0.0F, width.Value()), std::max(0.0F, height.Value())};
  }
};

// HuxerUI 0.7 的 OnFrame 在布局后执行。单独订阅尺寸，让下一帧只重组这个测量节点。
[[huxerui::composable]]
View AnimatedExtent(State<Size> size) {
  return Spacer().With(Frame{.width = size->width, .height = size->height});
}

struct SizeChanged : Event<void(Size)> {};

struct SizeAnimation {
  class Extension final : public NodeExtension {
  public:
    Extension(ViewNode&, const SizeAnimation&) {}

    void Update(ViewNode&, const SizeAnimation&) {}

    FrameResult OnFrame(ViewNode& node, const FrameInfo& frame) override {
      auto& motion = node.Cache<ContentMotion>(Size{});
      const auto& spec = *node.LayoutValue<SizeSpec>();
      const auto advance = [&](MotionController& axis, float target) {
        // 流式内容可能每帧都变高。先推进上一段，避免反复从零进度启动。
        const auto step = axis.Advance(frame);
        if (axis.Target() == target) return step;
        axis.AnimateTo(target, spec);
        return axis.Advance(frame);
      };
      const auto width = advance(motion.width, motion.target.width);
      const auto height = advance(motion.height, motion.target.height);
      const bool running = width.needs_frame || height.needs_frame;
      if (running || width.changed || height.changed) {
        EmitEvent<SizeChanged>(motion.Current());
      }
      return {.needs_frame = running};
    }
  };

  bool operator==(const SizeAnimation&) const = default;
};

class ContentLayout final : public Layout<ContentLayout> {
public:
  using Layout::Layout;

  static LayoutResult Measure(LayoutContext& context, ViewNode& node, Constraints constraints) {
    LayoutResult result;
    Size target = constraints.Constrain({});
    if (node.ChildCount() > 1) {
      auto& content = node.ChildAt(1);
      target = context.Measure(content, constraints);
      result.Place(content, {});
    }

    auto& motion = node.Cache<ContentMotion>(target);
    motion.target = target;
    const bool snap = std::holds_alternative<SnapSpec>(*node.LayoutValue<SizeSpec>());
    if (snap || constraints.min_width == constraints.max_width) motion.width.Set(target.width);
    if (snap || constraints.min_height == constraints.max_height) motion.height.Set(target.height);

    // 首次测量直接用自然尺寸。动画期间只约束外层，避免正文随插值宽度反复换行。
    const Size size = motion.width.IsRunning() || motion.height.IsRunning()
        ? context.Measure(node.ChildAt(0), constraints)
        : constraints.Constrain(motion.Current());
    result.SetSize(size);
    return result;
  }
};

} // namespace

[[huxerui::composable]]
huxerui::View AnimateContentSize(huxerui::View content, huxerui::AnimationSpec spec) {
  auto extent = UseState(Size{});
  return ContentLayout {
    AnimatedExtent(extent),
    content,
  }.LayoutValue<SizeSpec>(UseTheme().motion.reduced_motion ? SnapSpec{} : spec)
      .With(ClipChildren(), SizeAnimation{})
      .On<SizeChanged>([extent](Size size) { extent = size; });
}

} // namespace wideharness
