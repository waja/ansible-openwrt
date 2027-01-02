#!/bin/sh
# Wrapper for apk that simulates only the owut package, because the tests
# must not depend on the package servers. "Installing" it provides the OWUT
# test double at the path of the real package.

case "$*" in
  'info -e owut')
    test -x /usr/bin/owut
    ;;
  '--update-cache add owut')
    cp /root/owut /usr/bin/owut
    ;;
  *)
    exec /usr/bin/apk.real "$@"
    ;;
esac
