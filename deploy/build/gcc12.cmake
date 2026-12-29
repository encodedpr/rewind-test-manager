# Debian GCC 12 already diagnoses these POSIX builtins, as GCC 13 does upstream.
function(gcc12_options)
    if(TARGET ucrtbase_winetest)
        target_compile_options(ucrtbase_winetest PRIVATE
            -fno-builtin-execv -fno-builtin-execve -fno-builtin-execvp)
    endif()
    if(TARGET atl_apitest)
        # Keep the diagnostic for the intentional CString::Right(-40) test.
        set_property(SOURCE modules/rostests/apitests/atl/CString.cpp
            TARGET_DIRECTORY atl_apitest APPEND PROPERTY COMPILE_OPTIONS
            -Wno-error=stringop-overflow)
    endif()
    # Keep GCC 12 warnings visible in the optional ROSAPPS utilities.
    if(TARGET touch AND TARGET green AND TARGET regexpl)
        set_property(SOURCE modules/rosapps/applications/cmdutils/touch/touch.c
            TARGET_DIRECTORY touch APPEND PROPERTY COMPILE_OPTIONS -Wno-error=misleading-indentation)
        set_property(SOURCE modules/rosapps/drivers/green/pnp.c
            TARGET_DIRECTORY green APPEND PROPERTY COMPILE_OPTIONS -Wno-error=misleading-indentation)
        set_property(SOURCE modules/rosapps/applications/sysutils/regexpl/ShellCommandSACL.cpp
            TARGET_DIRECTORY regexpl APPEND PROPERTY COMPILE_OPTIONS -Wno-error=mismatched-new-delete)
    endif()
endfunction()
cmake_language(DEFER CALL gcc12_options)
