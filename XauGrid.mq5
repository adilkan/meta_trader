// Read-only M1 chart scale bridge. No trade calls, DLLs or network access.
#property indicator_chart_window
#property indicator_plots 0
#property indicator_buffers 0
#property version "1.00"

string prefix = "XauGrid";
double prevSlope = 0;
long prevHeight = 0;
long prevWidth = 0;
ulong lastShot = 0;

void Publish()
{
   if(_Symbol!="XAUUSD" || _Period!=PERIOD_M1 ||
      AccountInfoInteger(ACCOUNT_TRADE_MODE)!=ACCOUNT_TRADE_MODE_DEMO ||
      !ChartGetInteger(0,CHART_SHOW_GRID)) return;
   int w=(int)ChartGetInteger(0,CHART_WIDTH_IN_PIXELS);
   int h=(int)ChartGetInteger(0,CHART_HEIGHT_IN_PIXELS,0);
   if(w<240 || h<128) return;
   datetime dt;
   int pane;
   double top,bottom;
   if(!ChartXYToTimePrice(0,w/2,8,pane,dt,top) || pane!=0) return;
   if(!ChartXYToTimePrice(0,w/2,h-9,pane,dt,bottom) || pane!=0) return;
   double slope=(top-bottom)/(h-17);
   if(slope<=0) return;
   color grid=(color)ChartGetInteger(0,CHART_COLOR_GRID);
   ulong now=GetTickCount64();
   // Refresh the grid sample on scale changes, not on every market tick.
   if(prevWidth!=w || prevHeight!=h || MathAbs(prevSlope-slope)>0.000001
      || FileIsExist(prefix+".request"))
   {
      if(now-lastShot<500) return;
      lastShot=now;
      if(!ChartScreenShot(0,prefix+".bmp",w,h,ALIGN_RIGHT)) return;
      if(FileIsExist(prefix+".request")) FileDelete(prefix+".request");
      prevSlope=slope;
      prevWidth=w;
      prevHeight=h;
   }
   int file=FileOpen(prefix+".csv",FILE_WRITE|FILE_CSV|FILE_ANSI|FILE_SHARE_READ,';');
   if(file==INVALID_HANDLE) return;
   FileWrite(file,AccountInfoInteger(ACCOUNT_LOGIN),AccountInfoString(ACCOUNT_SERVER),
             _Symbol,PeriodSeconds(),ChartID(),w,h,DoubleToString(slope,10),
             (int)grid,lastShot,now,DoubleToString(ChartGetDouble(0,CHART_PRICE_MAX),8),
             DoubleToString(ChartGetDouble(0,CHART_PRICE_MIN),8));
   FileClose(file);
}

int OnInit()
{
   IndicatorSetString(INDICATOR_SHORTNAME,"XAU grid (M1, read only)");
   if(!EventSetMillisecondTimer(350)) return INIT_FAILED;
   Publish();
   return INIT_SUCCEEDED;
}

void OnTimer() { Publish(); }
void OnDeinit(const int reason) { EventKillTimer(); }
int OnCalculate(const int count,const int prev,const int begin,const double &price[])
{
   return count;
}
