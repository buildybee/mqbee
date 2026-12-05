from acl_renderer import acl_mode, render_acl_file


if __name__ == "__main__":
    if acl_mode() == "static":
        print(f"Rendered {render_acl_file()} NanoMQ ACL rules")
    else:
        print("Skipped static ACL render; HTTP ACL mode is active")