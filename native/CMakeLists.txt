cmake_minimum_required(VERSION 3.24)
project(ClickCamera LANGUAGES CXX)
if(NOT MSVC OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR "Use MSVC x64.")
endif()
set(CMAKE_CONFIGURATION_TYPES "Release;RelWithDebInfo" CACHE STRING "" FORCE)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CV "${CMAKE_CURRENT_SOURCE_DIR}/.deps/opencv/build")
set(ORT "${CMAKE_CURRENT_SOURCE_DIR}/.deps/onnxruntime-win-x64-1.24.4")
set(MODEL "${CMAKE_CURRENT_SOURCE_DIR}/../models/depth-anything-v2-small.onnx")
if(NOT EXISTS "${CV}/include/opencv2/core.hpp" OR NOT EXISTS "${ORT}/lib/onnxruntime.lib" OR NOT EXISTS "${MODEL}")
  message(FATAL_ERROR "Run native/setup.ps1 to prepare the SDKs and model.")
endif()
add_compile_options(/utf-8 /W4 /permissive- /MP /EHsc)
add_compile_definitions(NOMINMAX UNICODE _UNICODE WIN32_LEAN_AND_MEAN)
add_library(depth STATIC depth.cpp stereo.cpp fusion.cpp)
target_include_directories(depth SYSTEM PUBLIC "${CV}/include" PRIVATE "${ORT}/include")
target_link_libraries(depth PUBLIC "${CV}/x64/vc16/lib/opencv_world510.lib" "${ORT}/lib/onnxruntime.lib")
add_executable(ClickCamera WIN32 app.cpp)
target_link_libraries(ClickCamera PRIVATE depth comdlg32 shell32)
add_executable(DepthBench bench.cpp)
target_link_libraries(DepthBench PRIVATE depth)
add_custom_target(stage ALL
  COMMAND ${CMAKE_COMMAND} -E make_directory "${CMAKE_BINARY_DIR}/$<CONFIG>"
  COMMAND ${CMAKE_COMMAND} -E copy_if_different
    "${CV}/x64/vc16/bin/opencv_world510.dll"
    "${ORT}/lib/onnxruntime.dll" "${ORT}/lib/onnxruntime_providers_shared.dll"
    "${MODEL}" "${CMAKE_CURRENT_SOURCE_DIR}/../scene/fit.json"
    "${CMAKE_BINARY_DIR}/$<CONFIG>"
  COMMAND ${CMAKE_COMMAND} -E make_directory "${CMAKE_BINARY_DIR}/$<CONFIG>/licenses"
  COMMAND ${CMAKE_COMMAND} -E copy_if_different "${CV}/../LICENSE.txt" "${CMAKE_BINARY_DIR}/$<CONFIG>/licenses/OpenCV.txt"
  COMMAND ${CMAKE_COMMAND} -E copy_if_different "${ORT}/LICENSE" "${CMAKE_BINARY_DIR}/$<CONFIG>/licenses/ONNXRuntime.txt"
  COMMAND ${CMAKE_COMMAND} -E copy_if_different "${ORT}/ThirdPartyNotices.txt" "${CMAKE_BINARY_DIR}/$<CONFIG>/licenses"
  VERBATIM)
add_dependencies(ClickCamera stage)
add_dependencies(DepthBench stage)

option(FAST_SGBM "Use the pinned OpenCV 3-way source with AVX2 and parallel stripes" ON)
if(FAST_SGBM)
  if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/.deps/sgbm.inc")
    message(FATAL_ERROR "Run native/setup.ps1 or configure with -DFAST_SGBM=OFF")
  endif()
  file(STRINGS "${CMAKE_CURRENT_SOURCE_DIR}/.deps/sgbm.cpp" NOTICE LIMIT_COUNT 42)
  list(JOIN NOTICE "\n" NOTICE)
  file(GENERATE OUTPUT "${CMAKE_BINARY_DIR}/$<CONFIG>/licenses/SGBM.txt" CONTENT "${NOTICE}\n")
  target_sources(depth PRIVATE fast.cpp)
  target_include_directories(depth SYSTEM PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/.deps")
  target_compile_definitions(depth PRIVATE FAST_SGBM)
  set_source_files_properties(fast.cpp PROPERTIES COMPILE_OPTIONS "/arch:AVX2")
endif()

include(CTest)
if(BUILD_TESTING)
  add_executable(TestFusion test_fusion.cpp)
  target_link_libraries(TestFusion PRIVATE depth)
  add_dependencies(TestFusion stage)
  add_test(NAME sparse_fusion COMMAND TestFusion)
  set(REFERENCE "${CMAKE_CURRENT_SOURCE_DIR}/../scene/reference.jpg")
  add_test(NAME compute COMMAND DepthBench "${REFERENCE}" 2 "${CMAKE_BINARY_DIR}/test-result")
  set_tests_properties(compute PROPERTIES PASS_REGULAR_EXPRESSION "p95,")
  add_test(NAME win32_render COMMAND ClickCamera --smoke "${REFERENCE}" "${CMAKE_BINARY_DIR}/test-window.png")
  add_test(NAME reject_single_view COMMAND DepthBench "${CMAKE_BINARY_DIR}/test-window.png" 1)
  set_tests_properties(reject_single_view PROPERTIES DEPENDS win32_render WILL_FAIL TRUE)
endif()
