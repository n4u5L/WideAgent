cmake_minimum_required(VERSION 3.20)
project(WideHarness VERSION 0.1.0 LANGUAGES CXX)

set(HUXERUI_HOME "${CMAKE_CURRENT_SOURCE_DIR}/../../HuxerUI" CACHE PATH "HuxerUI source directory")
if(NOT TARGET HuxerUI::huxerui_static)
  set(HUXERUI_BUILD_SHARED OFF)
  set(HUXERUI_BUILD_STATIC ON)
  add_subdirectory("${HUXERUI_HOME}" "${CMAKE_CURRENT_BINARY_DIR}/huxerui-sdk" EXCLUDE_FROM_ALL)
endif()

huxerui_add_app(WideHarness
  SOURCES
    src/main.cpp
    src/components/animate_content_size.cpp
    src/components/chain_of_thought.cpp
    preview/chain_of_thought_preview.cpp
  RESOURCES resources
  RESOURCE_NAMESPACE wideharness
)
target_include_directories(WideHarness PRIVATE src)
