# Hobo's bindle on an ESP32-S3 board. See README.md.
cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(hobo-bindle)

# TensorFlow Lite Micro, for the wake word, turns -Wshadow on for itself, which its own
# sources then break: its warnings are not ours to mend, and would hide any of ours.
idf_component_get_property(tflite espressif__esp-tflite-micro COMPONENT_LIB)
target_compile_options(${tflite} PRIVATE -Wno-shadow)

# cJSON reads Hobo's messages in the bindle's task, and recurses once for each array or
# object nested in another: a message nested a hundred deep, as none of Hobo's is, overflowed
# that task's stack. One nested deeper than this it fails on, as on any that is not JSON.
# Public, so that main/bindle.c, whose task's stack is sized for it, sees it and checks it.
idf_component_get_property(json json COMPONENT_LIB)
target_compile_definitions(${json} PUBLIC CJSON_NESTING_LIMIT=8)
# ESP-SR (main/sound.c's echo cancelling) brings a second cJSON, espressif/cjson, whose limit
# is a setting of its own (sdkconfig.defaults) that comes onto main's compile line too, and
# whose cJSON_Parse the linker may take for the one above: the two must say the same.
if(NOT CONFIG_CJSON_NESTING_LIMIT EQUAL 8)
    message(FATAL_ERROR "espressif/cjson reads messages nested deeper than the bindle's stack "
            "is sized for: firmware/sdkconfig was made before sdkconfig.defaults set "
            "CONFIG_CJSON_NESTING_LIMIT, and ESP-IDF keeps what it says. Delete it and build "
            "again.")
endif()
