# Frame Sensor Logger

Logs sensor data (battery, temperatures, clocks, power rails) from a Steam Frame.
Includes a small HTML page to view the results.

![Sample image](https://geri43.github.io/steam-frame-sensor-logger/sample_image.png)

## Use

You need to launch this tool before starting e.g. a gaming session to start recording sensor data.

1. Copy `Frame Sensor Logger.desktop` and `frame_sensor_logger.py` to the same folder on the Frame.
2. Open a new `Desktop` in your Steam Frame, and open `Frame Sensor Logger.desktop`. You may need to mark it as executable first.
3. If that doesn't work, open a terminal in the same folder and run `python3 frame_sensor_logger.py`.
4. Pick how often data is saved to disk (1 to 5 seconds, default 5), and check which directory the results are being saved.
5. When you're done, close the terminal window or press Ctrl+C to stop recording sensor data.
6. On your PC, open `frame_csv_analyzer.html` in a browser (or https://geri43.github.io/steam-frame-sensor-logger) and drag `sensors.csv` in the results directory onto it.

Each session creates a new folder in `/home/steamos`:

```
frame_diag_20261206_194500/
    sensors.csv
    kernel.log
    kernel_capture_status.txt
    sensor_inventory.txt
    system_info.txt
    session_events.txt
```

## Notes

- It samples every 0.5 seconds and writes to disk every 5 seconds by default. If you are investigating sudden crashes, pick a lower number (1 is the minimum) before you start.
- Kernel messages may need root. If `kernel.log` is empty, run it with `sudo`.
