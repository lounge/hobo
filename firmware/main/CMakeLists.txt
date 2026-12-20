idf_component_register(
    SRCS "main.c" "settings.c" "network.c" "link.c" "bindle.c" "audio.c" "stand_in.c"
    INCLUDE_DIRS "."
    REQUIRES nvs_flash esp_wifi esp_netif esp_eth esp_event esp_partition esp_app_format json
             esp_timer esp_driver_uart esp_websocket_client
    EMBED_FILES "command.pcm")

# A warning in our code fails the build, as ruff fails the Python. ESP-IDF makes errors of
# most, but exempts these by name, which a plain -Werror does not undo.
target_compile_options(${COMPONENT_LIB} PRIVATE
    -Werror -Werror=unused-function -Werror=unused-variable -Werror=unused-but-set-variable
    -Werror=deprecated-declarations -Werror=extra)
