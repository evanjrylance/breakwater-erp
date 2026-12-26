"""Start the Breakwater ERP: python3 app.py [port]"""
import sys

if sys.version_info < (3, 12):
    sys.exit("This app needs Python 3.12 or newer. This is Python " + sys.version.split()[0] + ".")

if __name__ == "__main__":
    port = sys.argv[1] if len(sys.argv) > 1 else "8765"
    if not port.isdecimal() or not 0 <= int(port) <= 65535:
        sys.exit("The port must be a number from 1 to 65535, for example: python3 app.py 8766")
    from erp.web import serve
    serve(int(port))
