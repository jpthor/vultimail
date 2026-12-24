# Sourced by owner and alias builds after the HTTP archive has been built.
cp "$http_dir/exchange.h" "$http_dir/../build/libvmhttp.a" "$stage/"
http_libs='"vmhttp", "ssl", "crypto", "m", "pthread", "dl"'
if [[ -n ${VM_STATIC_LIBS:-} ]]; then
    cp "$VM_STATIC_LIBS"/libvm_{ssl,crypto}.a "$stage/"
    http_libs='"vmhttp", "vm_ssl", "vm_crypto", "m", "pthread", "dl"'
elif [[ $(uname -s) == Darwin ]]; then
    cp "$(brew --prefix openssl@3)"/lib/lib{ssl,crypto}.a "$stage/"
fi
