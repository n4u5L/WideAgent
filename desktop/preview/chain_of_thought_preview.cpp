#include "components/chain_of_thought.h"

#include <chrono>
#include <optional>

#include <huxerui/huxerui.h>
#include <wideharness_resources.h>

namespace wideharness {
namespace {
using namespace huxerui;
using namespace std::chrono_literals;

// 与 web/.preview/sample.ts 的步骤、顺序和耗时一致。
const std::vector<ThinkingStepView>& Sample() {
  static const std::vector<ThinkingStepView> steps{
    {.id = "plan", .title = "明确封面的构图要求",
     .details = "先确认横版封面需要的留白，再从工作区的照片中挑选能体现徒步主题的画面。", .duration_ms = 1800},
    {.id = "search", .title = "搜索网页", .tool_name = "search_web", .hint = "风景摄影 构图与留白",
     .details = "三分法\n让主体偏离中心，给标题留出空间。\n\n负空间\n利用主体周围的空间平衡画面。",
     .duration_ms = 1600, .meta = "2 条结果"},
    {.id = "scrape", .title = "抓取网页", .tool_name = "scrape_web", .hint = "https://en.wikipedia.org/wiki/Negative_space",
     .details = "负空间指画面主体周围及主体之间的空间，也可以用来形成独立的图形。", .duration_ms = 1200},
    {.id = "list", .title = "列出素材文件", .tool_name = "list_files",
     .details = "photos/\nlake.jpg\npeak.jpg\nvalley.jpg", .duration_ms = 600},
    {.id = "photos", .title = "读取文件", .tool_name = "workspace_read_file", .hint = "photos/ · 3 张图片",
     .details = "photos/ · 3 张图片", .duration_ms = 1400,
     .images = {{images::lake, "湖畔小屋"}, {images::peak, "雪山"}, {images::valley, "山谷"}}},
    {.id = "compare", .title = "对比画面构图和标题留白",
     .details = "湖畔小屋的倒影适合做跨页图。雪山主体居中，标题容易挡住山峰。"
                "第三张山谷的远近层次更丰富，斜射的阳光也能引导视线。",
     .duration_ms = 2400},
  };
  return steps;
}

std::vector<ThinkingStepView> ReplaySteps(int elapsed) {
  std::vector<ThinkingStepView> result;
  for (const auto& step : Sample()) {
    if (elapsed < 0) break;
    auto& current = result.emplace_back(step);
    if (elapsed < step.duration_ms) {
      current.duration_ms = elapsed;
      current.images.clear();
      current.meta.clear();
      if (step.tool_name.empty()) {
        // 不在 UTF-8 续字节处截断正在回放的文本。
        auto end = step.details.size() * elapsed / step.duration_ms;
        while (end > 0 && (step.details[end] & 0xc0) == 0x80) --end;
        current.details.resize(end);
      } else {
        current.details = step.hint;
      }
      break;
    }
    elapsed -= step.duration_ms;
  }
  return result;
}

View Brand(const ColorScheme& colors) {
  return Row {
    Image(images::layers).Tint(colors.primary).With(Frame{20.0F, 20.0F}),
    Text("WideHarness").Style({
        .font = Font::System(16.0F).WithWeight(FontWeight::SemiBold), .foreground = colors.on_surface
    }),
  }.With(Spacing(8), CrossAlign(CrossAxisAlignment::Center));
}

[[huxerui::composable]]
View Conversation(State<bool> playing, State<std::size_t> mode) {
  const auto& colors = UseTheme().colors;
  auto elapsed = UseState(-400);
  auto tasks = UseTaskScope();
  Lifecycle([=] {
    TaskHandle replay;
    if (playing) {
      replay = tasks.Launch([=]() -> Task<void> {
        int duration = 0;
        for (const auto& step : Sample()) duration += step.duration_ms;
        for (int t = -400; t < duration; t += 100) {
          elapsed = t;
          co_await Delay(100ms);
        }
        playing = false;
      });
    } else {
      elapsed = -400;
    }
    return [replay] { replay.Cancel(); };
  }, playing);
  const auto style = mode == 0 ? ChainOfThoughtStyle::Card : ChainOfThoughtStyle::Text;
  return Column {
    ChainOfThought(playing ? ReplaySteps(elapsed) : Sample(), playing, style).Key("thought"),
    playing ? View{} : Text("推荐第三张 valley.jpg。阳光沿山脊斜照进山谷，能把视线引向远方。"
                             "把标题放在左上方，就能保留山脊的完整轮廓。")
        .With(FontSize(15.0F), Foreground(colors.on_surface)).Key("answer"),
  }.With(CrossAlign(CrossAxisAlignment::Stretch), Spacing(16));
}

[[huxerui::composable]]
View Preview(State<std::optional<bool>> preference, bool dark) {
  const auto& colors = UseTheme().colors;
  auto playing = UseState(false);
  auto mode = UseState(std::size_t{0});
  return Column {
    Row {
      Brand(colors),
      Text("思考过程预览").LineLimit(1).Overflow(TextOverflow::Ellipsis)
          .With(Foreground(colors.on_surface_variant), FontSize(13.0F), LayoutPriority(-1.0F)),
      Spacer(),
      Button(dark ? "浅色" : "深色").OnClick([=] { preference = !dark; }),
    }.With(Padding(EdgeInsets::Symmetric(18, 10)), Spacing(10), CrossAlign(CrossAxisAlignment::Center)),
    Divider(),
    ScrollView(Stack {
      Column {
        Row {
          SegmentedButton({"卡片", "文本"}, mode).OnChanged([mode](std::size_t index) { mode = index; }),
          Spacer(),
          Button(playing ? "结束" : "回放").OnClick([playing] { playing = !playing; }),
        }.With(CrossAlign(CrossAxisAlignment::Center)),
        Divider(),
        Row {
          Text("从 photos 里选一张适合做户外徒步手册封面的照片。").With(
              Padding(EdgeInsets::Symmetric(16, 10)), FontSize(15), Background(colors.surface_container), CornerRadius(8)
          ),
        }.With(MainAlign(MainAxisAlignment::End), Padding(EdgeInsets{.top = 10, .left = 26})),
        Brand(colors),
        Conversation(playing, mode),
      }.With(
          Frame{.width = 768.0F, .max_width = 768.0F}, CrossAlign(CrossAxisAlignment::Stretch),
          Padding(EdgeInsets::Symmetric(20, 32)), Spacing(20)
      ),
    }.With(Align{HorizontalAlignment::Center, VerticalAlignment::Start})).FillViewport().With(Grow(), ScrollBar()),
  }.With(CrossAlign(CrossAxisAlignment::Stretch), Background(colors.background));
}

} // namespace

[[huxerui::composable]]
huxerui::View ChainOfThoughtPreview() {
  auto preference = UseState(std::optional<bool>{});
  const bool dark = preference->has_value() ? preference->value() : UseSystemThemeBrightness() == ThemeBrightness::Dark;
  auto theme = dark ? FlatDarkThemeSpec() : FlatLightThemeSpec();
  auto& colors = theme.colors;
  colors.background = colors.surface = dark ? Color::Rgb(25, 29, 29) : Color::White();
  colors.surface_container = dark ? Color::Rgb(36, 41, 40) : Color::Rgb(244, 247, 246);
  colors.on_surface = dark ? Color::Rgb(237, 241, 240) : Color::Rgb(32, 40, 39);
  colors.on_surface_variant = dark ? Color::Rgb(177, 188, 186) : Color::Rgb(103, 115, 114);
  colors.primary = dark ? Color::Rgb(115, 216, 192) : Color::Rgb(8, 120, 101);
  colors.on_primary = colors.background;
  colors.outline = dark ? Color::Rgb(81, 89, 87) : Color::Rgb(212, 220, 217);
  return FlatTheme {theme, Preview(preference, dark)};
}

} // namespace wideharness
