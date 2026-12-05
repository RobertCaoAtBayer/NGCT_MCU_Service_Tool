"""
Usage example
Short form:
cli_digest_test.py --digest 100 --verbose --use_integers_for_enums

Long form:
cli_digest_test.py --digest 100 --verbose

MCU simulator over TCP:
cli_digest_test.py --stream tcp --digest 100 --verbose
cli_digest_test.py --stream tcp --host 127.0.0.1 --port 5555 --digest 100
"""
import os

from cli_motor_controller_bin import BinaryMotorController, McuUsbStream, McuTcpStream, NgctCliLogger, DigestLogger, McuCommandMsg, MotorIndex, Result, INJECT_DIGEST_Response, MessageToDict


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Quick CLI test for digesting the motor controller binary protocol')
    parser.add_argument('--stream', choices=('usb', 'tcp'), default='usb',
                        help='Transport: usb (PDC serial) or tcp (mcu_simulator). Default: usb')
    parser.add_argument('--host', type=str, default=McuTcpStream.DEFAULT_HOST,
                        help='TCP host/IP when --stream tcp. Default: 127.0.0.1')
    parser.add_argument('--port', type=str, default=None,
                        help='USB serial port (default: autodetect), or TCP port when --stream tcp (default: 5555)')
    parser.add_argument('--output_dir', type=str, default="./output", help='The output directory')
    parser.add_argument('--digest', type=int, default=10, help='Number of digest counts to run. If 0, will not run digest.')
    parser.add_argument('--inject_digest', type=int, default=None, help='Number of inject digest counts to run. If 0, will not run digest.')
    parser.add_argument('--delay_in_ms', type=int, default=10, help='Delay in milliseconds between digest counts. Default is 10 ms.', metavar='DELAY_IN_MS')  # Changed to metavar for clarity
    parser.add_argument('--fill', action=argparse.BooleanOptionalAction, default=False, help='fill both syringes.')
    parser.add_argument('--use_integers_for_enums', action=argparse.BooleanOptionalAction, default=False, help='Use integers for enums in digest output. If False, will use enum names.')
    parser.add_argument('--verbose', action=argparse.BooleanOptionalAction, default=False,help='Verbose output')
    args = parser.parse_args()

    if not os.path.exists(args.output_dir):
        os.makedirs(args.output_dir, exist_ok=True)

    try:
        stream = BinaryMotorController.open_stream(
            stream_type=args.stream, port=args.port, host=args.host, output_dir=args.output_dir
        )
    except Exception as e:
        if args.stream == "tcp":
            print("Failed to open TCP stream", f"{args.host}:{args.port or McuTcpStream.DEFAULT_PORT}", e)
        else:
            print("Failed to open port", args.port, e)
        return
    screen_logger = NgctCliLogger()
    cli = BinaryMotorController(args.output_dir, stream, logging=screen_logger)

    if args.inject_digest:
        for i in range(args.inject_digest):
            inject_digest = McuCommandMsg.INJECT_DIGEST_Command()
            inject_digest.delay_in_ms = 0
            response = cli.send_inject_digest(inject_digest)
            if response.result == Result.RESULT_OK:
                inject_digest_response = response.data
                message_dict = MessageToDict(
                    inject_digest_response,
                    always_print_fields_with_no_presence=True,
                    preserving_proto_field_name=True,
                    use_integers_for_enums=False)
                row_data = [str(message_dict[x.name]) for x in INJECT_DIGEST_Response.DESCRIPTOR.fields]
                print("Inject digest", row_data)
        exit(1)  # temp



    if args.digest:
        counts = args.digest
        output_csv = cli.get_output_full_path("digest-%d.csv" % (counts,))
        print("Digesting %d counts to %s" % (counts, output_csv))
        logger = DigestLogger(output_csv, verbose=args.verbose, use_integers_for_enums=args.use_integers_for_enums)
        cli.digest_until_counts(counts, delay_in_ms=args.delay_in_ms, logger=logger)
        print("Digest completed. Output saved to", output_csv)

    if args.fill:
        fill = McuCommandMsg.FILL_Command()
        fill.motor = MotorIndex.MOTOR_FLUSH
        fill.volume_x10 = -1
        fill.speed_x10 = 40
        cli.send_fill(fill)
        fill = McuCommandMsg.FILL_Command()
        fill.motor = MotorIndex.MOTOR_CONTRAST
        fill.volume_x10 = -1
        fill.speed_x10 = 40
        cli.send_fill(fill)
        output_csv = cli.get_output_full_path("digest-fill.csv" )
        logger = DigestLogger(output_csv, verbose=args.verbose, use_integers_for_enums=args.use_integers_for_enums)
        cli.digest_until_not_busy(MotorIndex.MOTOR_ALL, logger=logger)


    print("done")


if __name__ == '__main__':
    main()
