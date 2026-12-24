#include "chain_of_thought.h"

#include <algorithm>
#include <format>
#include <utility>

#include <huxerui/huxerui.h>
#include <wideharness_resources.h>

#include "animate_content_size.h"

namespace wideharness {
namespace {
using namespace huxerui;

std::string Seconds(int ms) {
  return std::format("{:.1f}秒", ms / 1000.0);
}

std::string Summary(const std::vector<ThinkingStepView>& steps, bool loading) {
  if (steps.empty()) return "思考中…";
  if (loading) {
    const auto& step = steps.back();
    if (!step.tool_name.empty()) return "正在" + step.title;
    return step.title + " · " + Seconds(step.duration_ms);
  }
  int elapsed = 0;
  int calls = 0;
  for (const auto& step : steps) {
    elapsed += step.duration_ms;
    if (!step.tool_name.empty()) ++calls;
  }
  return std::format("已完成，用时{}秒，共调用{}个工具", (elapsed + 500) / 1000, calls);
}

const ImageResource& StepIcon(const ThinkingStepView& step) {
  if (step.tool_name.empty()) return images::thought;
  if (step.tool_name == "search_web") return images::search;
  if (step.tool_name == "scrape_web") return images::globe;
  if (step.tool_name == "workspace_read_file") return images::file;
  return images::folder;
}

View Chevron(Color color, float degrees) {
  return Image(images::chevron).Tint(color).With(
      Frame{16.0F, 16.0F}, Rotation(AnimateTo(degrees, TweenSpec{.duration = 0.18})), Semantics{.hidden = true}
  );
}

// 连接线随详情、图片和换行后的实际高度延伸。
struct StepLine {
  Color color;
  bool first;
  bool last;

  class Extension;
  bool operator==(const StepLine&) const = default;
};

class StepLine::Extension final : public NodeExtension {
public:
  Extension(ViewNode&, const StepLine& line) : line_(line) {}

  void Update(ViewNode&, const StepLine& line) {
    line_ = line;
    InvalidatePaint(PaintInvalidation::Content);
  }

  void PaintBehindContent(const ViewNode& node, PaintContext& paint) const override {
    if (!line_.first) paint.DrawLine({15.5F, 0.0F}, {15.5F, 8.0F}, line_.color, {.width = 1.0F});
    if (!line_.last) paint.DrawLine({15.5F, 34.0F}, {15.5F, node.Bounds().height}, line_.color, {.width = 1.0F});
  }

private:
  StepLine line_;
};

[[huxerui::composable]]
View Photo(DialogContext dialog, const StepImage& photo) {
  const auto& colors = UseTheme().colors;
  return Column {
    Row {
      Text(photo.description).With(Grow()),
      Button("关闭").OnClick([dialog] { dialog.Dismiss(); }),
    }.With(CrossAlign(CrossAxisAlignment::Center)),
    Image(photo.image).Fit(ImageFit::Contain).With(Grow(), Semantics{.label = photo.description}),
  }.With(
      Frame{600.0F, 450.0F}, Padding(16.0F), Spacing(10.0F), CrossAlign(CrossAxisAlignment::Stretch),
      Background(colors.surface), CornerRadius(12.0F)
  );
}

[[huxerui::composable]]
View Thumbnails(const std::vector<StepImage>& photos) {
  auto dialog = UseDialog();
  const float strip_width = (132.0F + 8.0F) * static_cast<float>(photos.size()) - 8.0F;
  return Stack {
    Row {
      ForEach(photos, [dialog](const StepImage& photo) {
        return Image(photo.image).Fit(ImageFit::Cover).With(
            Grow(), Frame{.max_height = 88.0F}, CornerRadius(5.0F), ClipChildren(),
            Focusable{}, PointerCursor(PointerCursorKind::Hand),
            Semantics{.role = SemanticRole::Button, .label = photo.description, .hint = "查看大图"}
        ).OnClick([dialog, photo] { dialog.Show(Photo, photo); });
      }),
    }.With(Frame{.max_width = strip_width}, Spacing(8.0F)),
  }.With(Padding(EdgeInsets{.top = 2.0F, .right = 8.0F, .bottom = 12.0F, .left = 34.0F}));
}

[[huxerui::composable]]
View Step(const ThinkingStepView& step, bool active, bool first, bool last) {
  const auto& colors = UseTheme().colors;
  auto open = UseState(false);
  const bool expandable = !step.details.empty();
  const Color muted = colors.on_surface_variant;
  const std::string meta = step.meta.empty() ? Seconds(step.duration_ms) : step.meta;
  auto row = Row {
    Image(StepIcon(step)).Tint(active ? colors.primary : muted).With(Frame{17.0F, 17.0F}, LayoutPriority(2)),
    Text(step.title).LineLimit(1).Overflow(TextOverflow::Ellipsis).With(LayoutPriority(1)),
    !step.hint.empty()
        ? Text(step.hint).LineLimit(1).Overflow(TextOverflow::Ellipsis).With(Grow(), FontSize(13.0F), Foreground(muted))
        : View(Spacer()),
    Text(meta).LineLimit(1).With(FontSize(13.0F), Foreground(muted), LayoutPriority(2)),
    expandable ? Chevron(muted, open ? 90.0F : 0.0F).With(LayoutPriority(2)) : View{},
  }.With(
      Frame{.height = 42.0F}, Spacing(10.0F), Padding(EdgeInsets::Symmetric(7.0F, 0.0F)),
      CrossAlign(CrossAxisAlignment::Center), CornerRadius(5.0F)
  );
  if (expandable) {
    row = std::move(row).With(
        Focusable{}, PointerCursor(PointerCursorKind::Hand),
        Semantics{.role = SemanticRole::Button, .label = step.title, .value = meta, .expanded = bool(open),
                  .busy = active, .descendants = SemanticDescendantPolicy::Exclude}
    ).OnClick([open] { open = !open; });
  }
  return Column {
    std::move(row),
    open && expandable ? Text(step.details).With(
        Foreground(muted), Padding(EdgeInsets{.right = 8.0F, .bottom = 10.0F, .left = 34.0F})
    ) : View{},
    step.images.empty() ? View{} : Thumbnails(step.images).Key("images"),
  }.With(CrossAlign(CrossAxisAlignment::Stretch), StepLine{colors.outline, first, last});
}

} // namespace

[[huxerui::composable]]
huxerui::View ChainOfThought(
    const std::vector<ThinkingStepView>& steps, bool loading, ChainOfThoughtStyle style, std::size_t preview_limit
) {
  const auto& colors = UseTheme().colors;
  auto expanded = UseState(false);
  if (steps.empty() && !loading) return View{};
  const bool card = style == ChainOfThoughtStyle::Card;
  const std::size_t count = steps.size();
  const std::size_t visible = expanded ? count : card ? std::min(count, preview_limit) : 0;
  std::vector<View> body;
  if (!card || count > preview_limit) {
    const auto label = card ? (expanded ? "收起" : std::format("展开更多（共{}步）", count)) : Summary(steps, loading);
    const auto color = card ? colors.primary : colors.on_surface_variant;
    body.push_back(Row {
      card ? Chevron(color, expanded ? -90.0F : 90.0F) : View{},
      Text(label).LineLimit(1).Overflow(TextOverflow::Ellipsis).With(Foreground(color), FontSize(13.0F)),
      !card && count ? Chevron(color, expanded ? 90.0F : 0.0F).With(LayoutPriority(1)) : View{},
    }.With(
        Frame{.height = card ? 36.0F : 34.0F}, Padding(EdgeInsets::Symmetric(card ? 7.0F : 4.0F, 0.0F)),
        Spacing(card ? 10.0F : 4.0F), CrossAlign(CrossAxisAlignment::Center), CornerRadius(5.0F),
        Enabled{count > 0}, Focusable{}, PointerCursor(PointerCursorKind::Hand),
        Semantics{.role = SemanticRole::Button, .label = label, .expanded = bool(expanded),
                  .descendants = SemanticDescendantPolicy::Exclude}
    ).OnClick([expanded] { expanded = !expanded; }));
  }
  if (card && !count) {
    body.push_back(Text("思考中…").VerticalAlign(TextVerticalAlign::Center).With(
        Frame{.height = 36.0F}, FontSize(13.0F), Foreground(colors.primary), Padding(EdgeInsets::Symmetric(7, 0))
    ));
  }
  for (std::size_t i = count - visible; i < count; ++i) {
    const bool last = i + 1 == count;
    body.push_back(Step(steps[i], loading && last, i == count - visible, last).Key(steps[i].id));
  }
  auto content = AnimateContentSize(Column(std::move(body)).With(CrossAlign(CrossAxisAlignment::Stretch)));
  if (!card) return content;
  return std::move(content).With(
      Background(colors.surface_container), CornerRadius(8.0F), Padding(EdgeInsets::Symmetric(12.0F, 8.0F))
  );
}

} // namespace wideharness
