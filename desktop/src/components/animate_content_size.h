#pragma once

#include <huxerui/animation.h>
#include <huxerui/view.h>

namespace wideharness {

/// 内容按目标尺寸排版，父布局逐帧收到裁剪后的尺寸。默认曲线与 Web AutoHeight 一致。
huxerui::View AnimateContentSize(
    huxerui::View content,
    huxerui::AnimationSpec spec = huxerui::TweenSpec{
        .duration = 0.2, .easing = huxerui::CubicBezierCurve{0.25F, 0.1F, 0.25F, 1.0F}
    }
);

} // namespace wideharness
