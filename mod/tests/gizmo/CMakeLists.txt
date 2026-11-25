# Standalone build of the gizmo offline test (no game, no other mod code):
#   cmake -S mod/tests/gizmo -B build/mod_gz -G Ninja && cmake --build build/mod_gz && build/mod_gz/gizmo_test
cmake_minimum_required(VERSION 3.25)
project(gizmo_test LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
set(SRC ${CMAKE_CURRENT_LIST_DIR}/../../src)
add_executable(gizmo_test ../gizmo_test.cpp ${SRC}/features/gizmo_math.cpp ${SRC}/features/ld_draw.cpp ${SRC}/features/ld_gizmo.cpp)
target_include_directories(gizmo_test PRIVATE ${SRC})
target_compile_options(gizmo_test PRIVATE /W4 /permissive- /utf-8)
enable_testing()
add_test(NAME gizmo_test COMMAND gizmo_test)
