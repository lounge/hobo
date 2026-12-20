# Hobo's bindle on an ESP32-S3 board. See README.md.
cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(hobo-bindle)

# TensorFlow Lite Micro, for the wake word, turns -Wshadow on for itself, which its own
# sources then break: its warnings are not ours to mend, and would hide any of ours.
idf_component_get_property(tflite espressif__esp-tflite-micro COMPONENT_LIB)
target_compile_options(${tflite} PRIVATE -Wno-shadow)
