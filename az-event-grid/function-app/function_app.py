import azure.functions as func
from monitor_ip_usage import monitor_ip_usage

app = func.FunctionApp()

@app.function_name("MonitorIPUsage")
@app.timer_trigger(arg_name="myTimer", schedule="0 */5 * * * *")
def timer_trigger(myTimer: func.TimerRequest) -> None:
    monitor_ip_usage(myTimer)
