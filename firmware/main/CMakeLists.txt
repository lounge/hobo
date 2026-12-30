# The microphone and speaker: the board's, or stand-ins that hear the recordings in Hobo's
# voice (main/Kconfig.projbuild). Each build needs ESP-SR and esp_codec_dev all the same:
# fetched for one build and not the other, they would be deleted and fetched again at each.
if(CONFIG_BINDLE_SOUND_BOARD)
    set(sound "sound.c" "resample.c")
    set(recorded)
else()
    set(sound "stand_in.c")
    set(recorded "command.pcm" "wake.pcm")
endif()
idf_component_register(
    SRCS "main.c" "settings.c" "network.c" "link.c" "bindle.c" "audio.c" ${sound}
         "lights.c" "wake_word.cc" "features.c" "update.c"
    INCLUDE_DIRS "."
    REQUIRES nvs_flash esp_wifi esp_netif esp_eth esp_event esp_partition esp_app_format json
             esp_timer esp_driver_uart esp_driver_i2c esp_driver_i2s esp_driver_gpio esp_ringbuf
             esp_websocket_client esp-tflite-micro esp-micro-speech-features led_strip
             esp_codec_dev esp-sr esp_https_ota esp_http_client app_update
    EMBED_FILES ${recorded})
# What the firmware is built for, where Hobo reads it in a build (update.c): kept, though
# nothing refers to it.
target_link_libraries(${COMPONENT_LIB} INTERFACE "-u bindle_desc")

# The wake word is the Mac bindle's microWakeWord model, run as its manifest says, so that
# the board and the Mac wake to the same: a model trained afresh comes with both.
set(bindle "${CMAKE_CURRENT_LIST_DIR}/../../packages/bindle/src/bindle")
set(manifest_file "${bindle}/hey_hobo.json")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${manifest_file}")
file(READ "${manifest_file}" manifest)
string(JSON model GET "${manifest}" model)
string(JSON cutoff GET "${manifest}" micro probability_cutoff)
string(JSON window GET "${manifest}" micro sliding_window_size)
string(JSON step_ms GET "${manifest}" micro feature_step_size)
string(JSON arena GET "${manifest}" micro tensor_arena_size)
# Aligned, as TensorFlow Lite Micro reads its numbers in place, which the chip cannot do from
# an odd address.
target_add_binary_data(${COMPONENT_LIB} "${bindle}/${model}" BINARY ALIGN 16
                       RENAME_TO wake_word_model)
target_compile_definitions(${COMPONENT_LIB} PRIVATE
    WAKE_WORD_MODEL="${model}" WAKE_WORD_CUTOFF=${cutoff} WAKE_WORD_WINDOW=${window}
    WAKE_WORD_STEP_MS=${step_ms} WAKE_WORD_ARENA=${arena})

# A warning in our code fails the build, as ruff fails the Python. ESP-IDF makes errors of
# most, but exempts these by name, which a plain -Werror does not undo.
target_compile_options(${COMPONENT_LIB} PRIVATE
    -Werror -Werror=unused-function -Werror=unused-variable -Werror=unused-but-set-variable
    -Werror=deprecated-declarations -Werror=extra)
